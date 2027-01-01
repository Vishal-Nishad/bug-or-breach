package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"
)

const (
	bookings = "bookings.events"
	releases = "releases.events"
	actions  = "agent.actions"
	logins   = "security.logins"

	incident = "11111111-1111-4111-8111-111111111111"
	proposal = "22222222-2222-4222-8222-222222222222"
	other    = "33333333-3333-4333-8333-333333333333"
)

func contract(t *testing.T) *Contract {
	t.Helper()
	file := os.Getenv("CONTRACT")
	if file == "" {
		file = "../contracts/events.asyncapi.yaml"
	}
	c, err := LoadContract(file)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

var lastID int

// event builds a message as the other services write it.
func event(kind string, at time.Time, data string) []byte {
	lastID++
	source := map[string]string{"booking": "/booking", "login": "/booking", "release": "/controller", "traffic": "/controller", "incident": "/agent",
		"proposal": "/approval-service"}[strings.Split(kind, ".")[0]]
	return fmt.Appendf(nil, `{"specversion": "1.0", "id": "00000000-0000-4000-8000-%012d", "source": "%s", "type": "bugorbreach.%s.v1",
		"time": "%s", "datacontenttype": "application/json", "data": %s}`,
		lastID, source, kind, at.Format("2006-01-02T15:04:05.000Z07:00"), data)
}

func booking(kind string, at time.Time, version string) []byte {
	return event("booking."+kind, at, `{"reservation_id": 7, "guest_id": 3, "unit_id": 5, "check_in_date": "2027-01-10",
		"check_out_date": "2027-01-12", "status": "confirmed", "app_version": "`+version+`"}`)
}

var noon = time.Date(2026, 12, 29, 12, 0, 0, 0, time.UTC)

func TestEveryEventOfTheContractIsKnown(t *testing.T) {
	c := contract(t)
	examples := map[string][][]byte{
		bookings: {booking("created", noon, "v1"), booking("changed", noon, "v2")},
		releases: {event("release.started", noon, `{"app_version": "v2"}`),
			event("traffic.changed", noon, `{"from_percent": 10, "to_percent": 0, "by": "human", "proposal_id": "`+proposal+`"}`)},
		actions: {event("incident.opened", noon, `{"incident_id": "`+incident+`"}`),
			event("incident.diagnosed", noon, `{"incident_id": "`+incident+`", "root_cause": "bad_release", "component": "booking-v2",
				"confidence": "high", "action": "rollback", "proposal_id": "`+proposal+`"}`),
			event("incident.closed", noon, `{"incident_id": "`+incident+`", "outcome": "recovered"}`),
			event("proposal.changed", noon, `{"proposal_id": "`+proposal+`", "status": "done", "by": "approval-service"}`)},
		logins: {event("login.attempted", noon, `{"outcome": "failed", "account": "00112233445566ff", "account_id": 7,
			"source": "ff00112233445566", "app_version": "v2"}`)},
	}
	if got := fmt.Sprint(c.Topics()); got != fmt.Sprint([]string{actions, bookings, releases, logins}) {
		t.Fatalf("topics: %s", got)
	}
	for topic, types := range c.topics {
		if len(types) != len(examples[topic]) {
			t.Errorf("%s has %d events, and %d examples here", topic, len(types), len(examples[topic]))
		}
		for _, example := range examples[topic] {
			e, err := c.Read(topic, example)
			if err != nil {
				t.Errorf("%s\n%s", err, example)
			}
			if !e.At.Equal(noon) || e.ID == "" || e.Source == "" {
				t.Errorf("not read: %+v", e)
			}
		}
	}
	e, _ := c.Read(actions, examples[actions][1])
	if *e.IncidentID != incident || *e.ProposalID != proposal {
		t.Errorf("not read: %+v", e)
	}
}

func TestAWrongMessageIsRefusedWithTheReason(t *testing.T) {
	c := contract(t)
	good := string(event("release.started", noon, `{"app_version": "v2"}`))
	for reason, message := range map[string]string{
		"not JSON":                     `{"specversion": "1.0"`,
		"no events of the type":        strings.Replace(good, "release.started", "release.exploded", 1),
		"type \"\"":                    `["a list"]`,
		"'id'":                         strings.Replace(good, `"id"`, `"no_id"`, 1),
		"at '/id'":                     strings.Replace(good, "00000000-", "zzz-", 1),
		"at '/time'":                   strings.Replace(good, "2026-12-29", "yesterday", 1),
		"at '/source'":                 strings.Replace(good, "/controller", "/agent", 1),
		"at '/data/app_version'":       strings.Replace(good, `"v2"`, `"v3"`, 1),
		"additional properties 'name'": strings.Replace(good, `{"app_version"`, `{"name": "Anna Berg", "app_version"`, 1),
	} {
		_, err := c.Read(releases, []byte(message))
		if err == nil || !strings.Contains(err.Error(), reason) || strings.Contains(err.Error(), "\n") {
			t.Errorf("want %q, got %v", reason, err)
		}
	}
	// The allowed causes are in another file, diagnosis.schema.json
	guess := event("incident.diagnosed", noon, `{"incident_id": "`+incident+`", "root_cause": "bad_luck", "component": "none",
		"confidence": "high", "action": "none"}`)
	if _, err := c.Read(actions, guess); err == nil || !strings.Contains(err.Error(), "root_cause") {
		t.Errorf("got %v", err)
	}
	if _, err := c.Read(bookings, []byte(good)); err == nil {
		t.Error("an event in the wrong topic must be refused")
	}
	if !json.Valid([]byte(good)) {
		t.Error("the example itself is broken")
	}
}
