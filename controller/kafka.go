package main

import (
	"context"
	"encoding/json"
	"log/slog"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
)

const (
	releasesTopic = "releases.events"
	service       = "booking" // the key. All events of one service go to one partition, so they stay in order
)

// Publisher sends the events to Kafka. The saved state keeps an event until Kafka has it. So nothing gets lost when Kafka
// or this program stops, and a rollback never waits for Kafka. But an event can arrive twice, always with the same ID.
type Publisher struct {
	Canary *Canary
	Kafka  *kgo.Client
}

func newPublisher(canary *Canary, brokers []string) (*Publisher, error) {
	client, err := kgo.NewClient(
		kgo.SeedBrokers(brokers...),
		kgo.ClientID("controller"),
		kgo.DefaultProduceTopic(releasesTopic),
		kgo.RecordDeliveryTimeout(10*time.Second),
	)
	return &Publisher{Canary: canary, Kafka: client}, err
}

// Run sends new events at once. After a problem it tries again when `every` has passed.
func (p *Publisher) Run(ctx context.Context, every time.Duration) {
	for {
		if err := p.Send(ctx); err != nil && ctx.Err() == nil {
			slog.Warn("events cannot be sent to Kafka", "waiting", len(p.Canary.Unsent()), "problem", err.Error())
		}
		select {
		case <-ctx.Done():
			return
		case <-p.Canary.News:
		case <-time.After(every):
		}
	}
}

// Send sends one event after the other, the oldest first. It stops at the first problem, so the order stays.
func (p *Publisher) Send(ctx context.Context) error {
	for _, e := range p.Canary.Unsent() {
		body, err := json.Marshal(cloudEvent(e))
		if err != nil {
			return err
		}
		record := &kgo.Record{Key: []byte(service), Value: body,
			Headers: []kgo.RecordHeader{{Key: "content-type", Value: []byte("application/cloudevents+json; charset=UTF-8")}}}
		if err := p.Kafka.ProduceSync(ctx, record).FirstErr(); err != nil {
			return err
		}
		if err := p.Canary.Sent(e.ID); err != nil {
			return err
		}
	}
	return nil
}

// cloudEvent gives the format of contracts/events.asyncapi.yaml. Two things stay out, because more people and programs
// read these events: the name of the person who approved, and the reason. The reason would be a ready answer for the agent.
func cloudEvent(e Event) map[string]any {
	kind, data := "bugorbreach.release.started.v1", map[string]any{"app_version": e.Version}
	if e.Type == "traffic" {
		kind = "bugorbreach.traffic.changed.v1"
		data = map[string]any{"from_percent": *e.From, "to_percent": *e.To, "by": e.By}
		if e.ProposalID != "" {
			data["proposal_id"] = e.ProposalID
		}
	}
	return map[string]any{
		"specversion":     "1.0",
		"id":              e.ID,
		"source":          "/controller",
		"type":            kind,
		"time":            e.At.Format(time.RFC3339Nano),
		"datacontenttype": "application/json",
		"data":            data,
	}
}
