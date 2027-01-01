package main

import (
	"context"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"strings"
	"testing"
	"time"

	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kfake"
	"github.com/twmb/franz-go/pkg/kgo"
)

// startKafka runs a small Kafka inside the test.
func startKafka(t *testing.T) (brokers []string, client *kgo.Client) {
	t.Helper()
	kafka, err := kfake.NewCluster(kfake.NumBrokers(1), kfake.SeedTopics(3, bookings, releases, actions, logins),
		kfake.SeedTopics(1, bookings+".failed", releases+".failed", actions+".failed", logins+".failed"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(kafka.Close)
	if client, err = kgo.NewClient(kgo.SeedBrokers(kafka.ListenAddrs()...)); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(client.Close)
	return kafka.ListenAddrs(), client
}

func send(t *testing.T, client *kgo.Client, topic, key string, at time.Time, value []byte) {
	t.Helper()
	r := &kgo.Record{Topic: topic, Key: []byte(key), Value: value, Timestamp: at,
		Headers: []kgo.RecordHeader{{Key: "content-type", Value: []byte("application/cloudevents+json; charset=UTF-8")}}}
	if err := client.ProduceSync(t.Context(), r).FirstErr(); err != nil {
		t.Fatal(err)
	}
}

// waiting says how many messages the reader has not confirmed.
func waiting(t *testing.T, client *kgo.Client) int64 {
	t.Helper()
	lag, err := kadm.NewClient(client).Lag(t.Context(), group)
	if err != nil {
		t.Fatal(err)
	}
	l := lag[group]
	if l.Error() != nil || len(l.Lag) == 0 {
		return -1
	}
	return l.Lag.Total()
}

// read runs the reader until it has confirmed everything, and stops it.
func read(t *testing.T, brokers []string, client *kgo.Client, s *testSaver) {
	t.Helper()
	r, err := newReader(brokers, s.Saver)
	if err != nil {
		t.Fatal(err)
	}
	ctx, stop := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() { defer close(done); r.Run(ctx) }()
	for end := time.Now().Add(15 * time.Second); waiting(t, client) != 0; time.Sleep(20 * time.Millisecond) {
		if time.Now().After(end) {
			t.Fatalf("%d messages are still waiting", waiting(t, client))
		}
	}
	stop()
	<-done
}

func everything(t *testing.T, brokers []string, topic string) (all []*kgo.Record) {
	t.Helper()
	client, err := kgo.NewClient(kgo.SeedBrokers(brokers...), kgo.ConsumeTopics(topic), kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()))
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	for {
		ctx, cancel := context.WithTimeout(t.Context(), 500*time.Millisecond)
		found := client.PollFetches(ctx).Records()
		cancel()
		if len(found) == 0 {
			return all
		}
		all = append(all, found...)
	}
}

func TestTheReaderSavesEverythingAndMovesTheBadOnes(t *testing.T) {
	store, _ := database(t)
	brokers, client := startKafka(t)
	s := newSaver(t, store)
	for i := range 20 {
		send(t, client, bookings, fmt.Sprint(i), noon, booking("created", noon, "v1"))
	}
	send(t, client, bookings, "7", noon, []byte("\x00 not an event"))
	send(t, client, releases, "booking", noon, event("release.started", noon, `{"app_version": "v2"}`))
	send(t, client, releases, "booking", noon, event("release.started", noon, `{"app_version": "v9"}`))
	send(t, client, releases, "booking", noon, event("release.started", noon, `{"app_version": "v1"}`))
	read(t, brokers, client, s)
	s.want(t, map[string]int{isNew: 22, isFailed: 2})

	bad := everything(t, brokers, bookings+".failed")
	if len(bad) != 1 || string(bad[0].Value) != "\x00 not an event" || string(bad[0].Key) != "7" {
		t.Fatalf("the original must arrive unchanged: %v", bad)
	}
	headers := map[string]string{}
	for _, h := range bad[0].Headers {
		headers[h.Key] = string(h.Value)
	}
	if headers["failed-reason"] != "this is not JSON" || headers["failed-partition"] == "" || headers["failed-offset"] == "" ||
		headers["content-type"] == "" {
		t.Fatalf("headers: %v", headers)
	}
	if n := len(everything(t, brokers, releases+".failed")); n != 1 {
		t.Fatalf("%d failed releases", n)
	}

	// After a normal stop, the next reader starts where this one ended
	s = newSaver(t, store)
	send(t, client, bookings, "1", noon, booking("changed", noon, "v1"))
	read(t, brokers, client, s)
	s.want(t, map[string]int{isNew: 1})
}

func TestAfterACrashNothingIsLostAndNothingIsTwice(t *testing.T) {
	store, _ := database(t)
	brokers, client := startKafka(t)
	var values [][]byte
	for i := range 30 {
		values = append(values, booking("created", noon, "v1"))
		send(t, client, bookings, fmt.Sprint(i), noon, values[i])
	}
	// It saved 10 of them, and stopped before it could tell Kafka
	if err := newSaver(t, store).Save(t.Context(), records(bookings, values[:10]...)); err != nil {
		t.Fatal(err)
	}
	s := newSaver(t, store)
	read(t, brokers, client, s)
	s.want(t, map[string]int{isNew: 20, isRepeated: 10})
	if n := store.count(t); n != 30 {
		t.Fatalf("%d rows", n)
	}
}

func TestWithoutTheDatabaseTheMessagesWaitInKafka(t *testing.T) {
	store, away := database(t)
	brokers, client := startKafka(t)
	send(t, client, bookings, "1", noon, booking("created", noon, "v1"))
	away.Store(true)
	store.db.Reset()
	s := newSaver(t, store)
	go func() {
		time.Sleep(time.Second)
		away.Store(false)
	}()
	read(t, brokers, client, s)
	s.want(t, map[string]int{isNew: 1})
	if n := len(everything(t, brokers, bookings+".failed")); n != 0 {
		t.Fatalf("%d good messages were moved away", n)
	}
}

type sent struct {
	topic, key string
	at, in     time.Time // when it happened, and when it reached Kafka
	value      []byte
}

// story is an incident as it really happens, with things around it that do and do not belong to it.
func story() []sent {
	at := func(minutes float64) time.Time { return noon.Add(time.Duration(minutes * float64(time.Minute))) }
	var all []sent
	add := func(topic, key string, minutes float64, value func(time.Time) []byte) {
		all = append(all, sent{topic, key, at(minutes), at(minutes), value(at(minutes))})
	}
	of := func(kind, data string) func(time.Time) []byte {
		return func(at time.Time) []byte { return event(kind, at, data) }
	}
	add(releases, "booking", -120, of("release.started", `{"app_version": "v1"}`)) // too long ago
	add(releases, "booking", -9, of("release.started", `{"app_version": "v2"}`))   // the cause
	add(actions, other, -8, of("incident.opened", `{"incident_id": "`+other+`"}`)) // another incident
	add(actions, incident, 0, of("incident.opened", `{"incident_id": "`+incident+`"}`))
	add(actions, incident, 0.1, of("incident.diagnosed", `{"incident_id": "`+incident+`", "root_cause": "bad_release",
		"component": "booking-v2", "confidence": "high", "action": "rollback", "proposal_id": "`+proposal+`"}`))
	add(actions, proposal, 0.2, of("proposal.changed", `{"proposal_id": "`+proposal+`", "status": "waiting", "by": "agent"}`))
	add(actions, proposal, 1, of("proposal.changed", `{"proposal_id": "`+proposal+`", "status": "acting", "by": "person"}`))
	add(releases, "booking", 1.1, of("traffic.changed", `{"from_percent": 10, "to_percent": 0, "by": "human", "proposal_id": "`+proposal+`"}`))
	add(actions, proposal, 1.2, of("proposal.changed", `{"proposal_id": "`+proposal+`", "status": "done", "by": "approval-service"}`))
	add(actions, incident, 4, of("incident.closed", `{"incident_id": "`+incident+`", "outcome": "recovered"}`))
	add(releases, "booking", 30, of("traffic.changed", `{"from_percent": 0, "to_percent": 10, "by": "human"}`)) // later
	for i := range 40 {
		version := map[bool]string{true: "v2", false: "v1"}[i%4 == 0]
		add(bookings, fmt.Sprint(i), -12+float64(i)/2, func(at time.Time) []byte { return booking("created", at, version) })
	}
	return all
}

func short(t *testing.T, store *Store) string {
	t.Helper()
	timeline, err := store.Timeline(t.Context(), incident)
	if err != nil {
		t.Fatal(err)
	}
	var lines []string
	for _, e := range timeline.Events {
		lines = append(lines, fmt.Sprintf("%+.1f %s", e.At.Sub(noon).Minutes(), strings.Split(e.Type, ".")[1]+" "+strings.Split(e.Type, ".")[2]))
	}
	return strings.Join(lines, "\n")
}

const wanted = `-9.0 release started
+0.0 incident opened
+0.1 incident diagnosed
+0.2 proposal changed
+1.0 proposal changed
+1.1 traffic changed
+1.2 proposal changed
+4.0 incident closed`

func TestTheTimelineIsTheSameInWhateverOrderTheEventsArrive(t *testing.T) {
	store, _ := database(t)
	all, first := story(), ""
	for range 5 {
		if _, err := store.db.Exec(t.Context(), "DELETE FROM events"); err != nil {
			t.Fatal(err)
		}
		rand.Shuffle(len(all), func(i, j int) { all[i], all[j] = all[j], all[i] })
		for _, m := range all { // one after the other, each in its own transaction
			if err := newSaver(t, store).Save(t.Context(), records(m.topic, m.value)); err != nil {
				t.Fatal(err)
			}
		}
		if got := short(t, store); got != wanted {
			t.Fatalf("got:\n%s", got)
		}
		timeline, _ := store.Timeline(t.Context(), incident)
		text, _ := json.Marshal(timeline)
		if first == "" {
			first = string(text)
		} else if string(text) != first {
			t.Fatalf("not the same:\n%s\n%s", first, text)
		}
		v1, v2 := 0, 0
		for _, m := range timeline.Bookings {
			v1, v2 = v1+m.V1, v2+m.V2
		}
		// One booking every 30 seconds, from 12 minutes before the alert until the end after 4 minutes
		if v1 != 24 || v2 != 9 || len(timeline.Bookings) != 17 || *timeline.Cause != "bad_release" || *timeline.Outcome != "recovered" {
			t.Fatalf("%d and %d bookings in %d minutes, %+v", v1, v2, len(timeline.Bookings), timeline.Incident)
		}
	}
}

func TestAnOpenIncidentHasATimelineToo(t *testing.T) {
	store, _ := database(t)
	now := time.Now().UTC().Truncate(time.Millisecond)
	if err := newSaver(t, store).Save(t.Context(), records(actions, event("incident.opened", now, `{"incident_id": "`+incident+`"}`))); err != nil {
		t.Fatal(err)
	}
	timeline, err := store.Timeline(t.Context(), incident)
	if err != nil || len(timeline.Events) != 1 || timeline.ClosedAt != nil || timeline.Cause != nil {
		t.Fatalf("%+v %v", timeline, err)
	}
	if _, err := store.Timeline(t.Context(), other); err != errNotFound {
		t.Fatal(err)
	}
	if found, err := store.Incidents(t.Context(), 10); err != nil || len(found) != 1 {
		t.Fatalf("%v %v", found, err)
	}
}

func TestAReplayTwiceMakesNoDuplicates(t *testing.T) {
	store, _ := database(t)
	brokers, client := startKafka(t)
	all := story()
	for i, m := range all {
		if m.key == proposal { // Kafka was away, so these arrived an hour later
			m.in = m.in.Add(time.Hour)
		}
		send(t, client, m.topic, m.key, m.in, m.value)
		if i%10 == 0 {
			send(t, client, m.topic, m.key, m.in, m.value) // some arrive twice
		}
	}
	send(t, client, actions, incident, noon, []byte("broken"))
	read(t, brokers, client, newSaver(t, store))
	before, _ := store.Timeline(t.Context(), incident)
	rows, failed := store.count(t), len(everything(t, brokers, actions+".failed"))

	replay := func(incident string, want map[string]int) {
		t.Helper()
		got, err := Replay(t.Context(), brokers, newSaver(t, store).Saver, incident)
		if err != nil || fmt.Sprint(got) != fmt.Sprint(want) {
			t.Fatalf("got %v, want %v. %v", got, want, err)
		}
		if n := store.count(t); n != rows {
			t.Fatalf("%d rows, and %d before", n, rows)
		}
	}
	for range 2 { // 8 events of the timeline, the other incident, 33 bookings, and what arrived twice
		replay(incident, map[string]int{isRepeated: 8 + 1 + 33 + 3, isFailed: 1})
	}

	// The same way repairs a loss, and the result is the same as before
	if _, err := store.db.Exec(t.Context(), "DELETE FROM events WHERE type LIKE '%proposal%' OR type LIKE '%booking%'"); err != nil {
		t.Fatal(err)
	}
	if short(t, store) == wanted {
		t.Fatal("nothing was deleted")
	}
	replay("", map[string]int{isNew: 43, isRepeated: rows - 43 + 6, isFailed: 1})
	after, _ := store.Timeline(t.Context(), incident)
	if fmt.Sprintf("%s", must(json.Marshal(after))) != fmt.Sprintf("%s", must(json.Marshal(before))) || short(t, store) != wanted {
		t.Fatalf("got:\n%s", short(t, store))
	}

	// The reader and the .failed topic do not notice it
	if n := len(everything(t, brokers, actions+".failed")); n != failed || failed != 1 {
		t.Fatalf("%d failed messages, and %d before", n, failed)
	}
	if n := waiting(t, client); n != 0 {
		t.Fatalf("%d messages wait for the reader", n)
	}
}

func TestAReplayOfAnUnknownIncidentSaysSo(t *testing.T) {
	store, _ := database(t)
	brokers, _ := startKafka(t)
	if _, err := Replay(t.Context(), brokers, newSaver(t, store).Saver, other); err != errNotFound {
		t.Fatal(err)
	}
	// In an empty Kafka there is nothing to wait for
	if counts, err := Replay(t.Context(), brokers, newSaver(t, store).Saver, ""); err != nil || len(counts) != 0 {
		t.Fatalf("%v %v", counts, err)
	}
}

func must[T any](value T, err error) T {
	if err != nil {
		panic(err)
	}
	return value
}
