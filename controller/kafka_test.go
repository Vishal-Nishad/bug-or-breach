package main

import (
	"context"
	"encoding/json"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/twmb/franz-go/pkg/kfake"
	"github.com/twmb/franz-go/pkg/kgo"
)

// startKafka runs a small Kafka inside the test. An empty port means any.
func startKafka(t *testing.T, ports ...int) *kfake.Cluster {
	t.Helper()
	options := []kfake.Opt{kfake.NumBrokers(1), kfake.SeedTopics(3, releasesTopic)}
	if len(ports) > 0 {
		options = append(options, kfake.Ports(ports...))
	}
	kafka, err := kfake.NewCluster(options...)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(kafka.Close)
	return kafka
}

func (s *setup) publisher(brokers []string) *Publisher {
	s.t.Helper()
	p, err := newPublisher(s.canary, brokers)
	if err != nil {
		s.t.Fatal(err)
	}
	s.t.Cleanup(p.Kafka.Close)
	return p
}

func (s *setup) publish(p *Publisher) error {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	return p.Send(ctx)
}

// received reads everything in the topic.
func received(t *testing.T, brokers []string) []*kgo.Record {
	t.Helper()
	client, err := kgo.NewClient(kgo.SeedBrokers(brokers...), kgo.ConsumeTopics(releasesTopic),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()))
	if err != nil {
		t.Fatal(err)
	}
	defer client.Close()
	var records []*kgo.Record
	for {
		ctx, cancel := context.WithTimeout(context.Background(), 700*time.Millisecond)
		found := client.PollFetches(ctx).Records()
		cancel()
		if len(found) == 0 {
			return records
		}
		records = append(records, found...)
	}
}

func event(t *testing.T, r *kgo.Record) (id, kind string, data map[string]any) {
	t.Helper()
	var e struct {
		ID, Type, Source, Specversion, Time string
		Data                                map[string]any
	}
	if err := json.Unmarshal(r.Value, &e); err != nil {
		t.Fatal(err)
	}
	if _, err := time.Parse(time.RFC3339Nano, e.Time); err != nil || e.Specversion != "1.0" || e.Source != "/controller" {
		t.Fatalf("not a valid event: %s", r.Value)
	}
	return e.ID, e.Type, e.Data
}

func TestChangesAndStartsArriveInKafkaInOrder(t *testing.T) {
	s, kafka := newSetup(t, "advisory"), startKafka(t)
	_ = s.canary.RecordStart("v2", time.Now().Add(-time.Minute))
	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(0, 1, "p1")), 200)
	if err := s.canary.AutoRollback(context.Background(), 2, "v2 p95 is 2348 ms and v1 p95 is 70 ms"); err != nil {
		t.Fatal(err)
	}
	if err := s.publish(s.publisher(kafka.ListenAddrs())); err != nil {
		t.Fatal(err)
	}

	records := received(t, kafka.ListenAddrs())
	wanted := []struct {
		kind string
		data map[string]any
	}{
		{"bugorbreach.release.started.v1", map[string]any{"app_version": "v2"}},
		{"bugorbreach.traffic.changed.v1", map[string]any{"from_percent": 10.0, "to_percent": 0.0, "by": "human", "proposal_id": "p1"}},
		{"bugorbreach.traffic.changed.v1", map[string]any{"from_percent": 0.0, "to_percent": 0.0, "by": "automatic rule"}},
	}
	if len(records) != len(wanted) {
		t.Fatalf("got %d events", len(records))
	}
	seen := map[string]bool{}
	for i, r := range records {
		id, kind, data := event(t, r)
		if id == "" || seen[id] || kind != wanted[i].kind || !reflect.DeepEqual(data, wanted[i].data) {
			t.Fatalf("event %d: %s", i, r.Value)
		}
		seen[id] = true
		if string(r.Key) != "booking" || r.Partition != records[0].Partition {
			t.Fatalf("event %d can lose its order: key %s, partition %d", i, r.Key, r.Partition)
		}
		// The name of a person is private, and the reason would be a ready answer for the agent
		if text := string(r.Value); strings.Contains(text, "vishal") || strings.Contains(text, "2348") {
			t.Fatalf("too much in the event: %s", text)
		}
	}
	if len(s.canary.Unsent()) != 0 {
		t.Fatalf("still waiting: %v", s.canary.Unsent())
	}
}

func TestARollbackWorksWithoutKafkaAndItsEventArrivesLater(t *testing.T) {
	s := newSetup(t, "advisory")
	first := startKafka(t)
	address := first.ListenAddrs()
	first.Close() // from now on nobody answers at this address

	before := time.Now()
	want(t, s.send("POST", "/v1/canary/rollback", "k1", `{"expected_version":1,"proposal_id":"p1","approved_by":"vishal"}`), 200)
	if took := time.Since(before); took > time.Second {
		t.Fatalf("the rollback waited for Kafka: %s", took)
	}
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := s.publisher(address).Send(ctx); err == nil {
		t.Fatal("it must notice that Kafka is away")
	}

	s.start("advisory") // the controller restarts, so only the saved state is left
	kafka := startKafka(t)
	p := s.publisher(kafka.ListenAddrs())
	for range 2 { // the second time there is nothing left to send
		if err := s.publish(p); err != nil {
			t.Fatal(err)
		}
	}
	if records := received(t, kafka.ListenAddrs()); len(records) != 1 {
		t.Fatalf("got %d events, want 1", len(records))
	}
}

func TestRunSendsANewEventAtOnce(t *testing.T) {
	s, kafka := newSetup(t, "advisory"), startKafka(t)
	ctx, stop := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); s.publisher(kafka.ListenAddrs()).Run(ctx, time.Hour) }()
	time.Sleep(200 * time.Millisecond) // it found nothing and waits now

	want(t, s.send("POST", "/v1/canary/weight", "k1", weight(50, 1, "p1")), 200)
	for end := time.Now().Add(5 * time.Second); len(s.canary.Unsent()) > 0 && time.Now().Before(end); {
		time.Sleep(20 * time.Millisecond)
	}
	stop()
	<-done
	if records := received(t, kafka.ListenAddrs()); len(records) != 1 {
		t.Fatalf("got %d events, want 1", len(records))
	}
}
