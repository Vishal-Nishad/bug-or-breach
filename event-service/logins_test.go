package main

import (
	"encoding/json"
	"fmt"
	"net/url"
	"testing"
	"time"
)

func login(at time.Time, outcome string, account, source int) []byte {
	return event("login.attempted", at, fmt.Sprintf(
		`{"outcome": %q, "account": "%016x", "source": "%016x", "app_version": "v1"}`, outcome, account, source))
}

func TestLoginsOfAPeriodTheNewestFirst(t *testing.T) {
	store, _ := database(t)
	noon := time.Date(2026, 12, 31, 12, 0, 0, 0, time.UTC)
	all := records("security.logins", login(noon.Add(-time.Second), "failed", 1, 1), login(noon, "failed", 2, 1),
		login(noon.Add(time.Minute), "succeeded", 3, 1), login(noon.Add(2*time.Minute), "failed", 4, 1))
	all = append(all, records("bookings.events", booking("created", noon.Add(time.Second), "v1"))...)
	saver := newSaver(t, store)
	if err := saver.Save(t.Context(), all); err != nil {
		t.Fatal(err)
	}
	saver.want(t, map[string]int{isNew: 5})
	accounts := func(limit int) string {
		found := must(store.Logins(t.Context(), noon, noon.Add(2*time.Minute), limit))
		text := fmt.Sprint(found.Complete)
		for _, l := range found.Logins {
			text += fmt.Sprintf(" %s:%s", l.Account[15:], l.Outcome)
		}
		return text
	}
	// The start belongs to the period and the end does not. So two periods side by side count nothing twice
	if got := accounts(10); got != "true 3:succeeded 2:failed" {
		t.Error(got)
	}
	if got := accounts(1); got != "false 3:succeeded" {
		t.Errorf("a cut list must say so: %s", got)
	}

	api := newAPI(store, newMetrics())
	ask := func(from, to string, code int) string {
		return get(t, api, "/v1/logins?"+url.Values{"from": {from}, "to": {to}}.Encode(), code)
	}
	var found Logins
	if err := json.Unmarshal([]byte(ask("2026-12-31T13:00:00+01:00", "2026-12-31T12:02:00.5Z", 200)), &found); err != nil || len(found.Logins) != 3 {
		t.Errorf("%v %v", found, err)
	}
	if empty := ask("2026-12-30T12:00:00Z", "2026-12-30T13:00:00Z", 200); empty != "{\"logins\":[],\"complete\":true}\n" {
		t.Error(empty)
	}
	for _, wrong := range [][2]string{{"", ""}, {"yesterday", "2026-12-31T12:00:00Z"}, {"2026-12-31T12:00:00Z", "2026-12-31T11:00:00Z"},
		{"2026-12-01T12:00:00Z", "2026-12-31T12:00:00Z"}} {
		ask(wrong[0], wrong[1], 422)
	}
}
