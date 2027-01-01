package main

import (
	"context"
	"log/slog"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/twmb/franz-go/pkg/kgo"
)

const outboxBatch = 100

// Relay sends the outbox of one other service to Kafka. The agent and the approval service save their events in a table of
// their own database, and never reach Kafka. Each has its own relay, with its own login.
//
// An event is deleted only after Kafka has it. If the relay stops in between, it sends the event again, with the same ID.
type Relay struct {
	Database string
	Kafka    *kgo.Client
	Every    time.Duration // how often it looks for new events
	Waiting  prometheus.Gauge
	Oldest   prometheus.GaugeFunc
	oldest   atomic.Pointer[time.Time] // when the oldest waiting event was saved, nil if none waits
}

func newRelay(database string, brokers []string) (*Relay, error) {
	client, err := kgo.NewClient(kgo.SeedBrokers(brokers...), kgo.ClientID("outbox-relay"), kgo.RecordDeliveryTimeout(10*time.Second))
	r := &Relay{Database: database, Kafka: client, Every: time.Second,
		Waiting: prometheus.NewGauge(prometheus.GaugeOpts{Name: "outbox_waiting", Help: "Events that still have to be sent"})}
	// Calculated when Prometheus asks. One try can take 10 seconds, and a saved number would stand still for that time
	r.Oldest = prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "outbox_oldest_seconds", Help: "How long the oldest of them has waited"},
		func() float64 {
			if saved := r.oldest.Load(); saved != nil {
				return max(0, time.Since(*saved).Seconds())
			}
			return 0
		})
	return r, err
}

func (r *Relay) Run(ctx context.Context) {
	defer r.Kafka.Close()
	pause := r.Every
	for ctx.Err() == nil {
		worked, err := r.work(ctx)
		if worked {
			pause = r.Every
		}
		if ctx.Err() == nil {
			slog.Warn("events cannot be sent, trying again", "seconds", pause.Seconds(), "problem", err.Error())
		}
		_ = sleep(ctx, pause)
		pause = min(2*pause, longestPause)
	}
}

// work sends until there is a problem. `worked` says whether something was fine before that.
func (r *Relay) work(ctx context.Context) (worked bool, err error) {
	db, err := pgx.Connect(ctx, r.Database)
	if err != nil {
		return false, err
	}
	defer func() { // it also gives the lock back
		ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 2*time.Second)
		defer cancel()
		_ = db.Close(ctx)
	}()
	// Only one relay may send. Two could mix up the order
	for alone := false; !alone; {
		if err := db.QueryRow(ctx, "SELECT pg_try_advisory_lock(hashtext('outbox'))").Scan(&alone); err != nil {
			return false, err
		}
		if !alone {
			if err := sleep(ctx, 5*r.Every); err != nil {
				return false, err
			}
		}
	}
	for {
		sent, err := r.send(ctx, db)
		if err != nil {
			return worked, err
		}
		worked = true
		if sent < outboxBatch {
			if err := sleep(ctx, r.Every); err != nil {
				return worked, err
			}
		}
	}
}

// send sends the oldest events. When one fails, those before it are done, and the others are sent again later. So the
// events with the same key stay in order.
func (r *Relay) send(ctx context.Context, db *pgx.Conn) (int, error) {
	var waiting int
	var oldest *time.Time
	if err := db.QueryRow(ctx, "SELECT count(*), min(created_at) FROM outbox").Scan(&waiting, &oldest); err != nil {
		return 0, err
	}
	r.Waiting.Set(float64(waiting))
	r.oldest.Store(oldest)
	if waiting == 0 {
		return 0, nil
	}
	rows, _ := db.Query(ctx, "SELECT position, destination, key, body::text FROM outbox ORDER BY position LIMIT $1", outboxBatch)
	var positions []int64
	var records []*kgo.Record
	var position int64
	var topic, key, body string
	if _, err := pgx.ForEachRow(rows, []any{&position, &topic, &key, &body}, func() error {
		positions = append(positions, position)
		records = append(records, &kgo.Record{Topic: topic, Key: []byte(key), Value: []byte(body),
			Headers: []kgo.RecordHeader{{Key: "content-type", Value: []byte("application/cloudevents+json; charset=UTF-8")}}})
		return nil
	}); err != nil {
		return 0, err
	}
	failed := map[*kgo.Record]error{}
	for _, result := range r.Kafka.ProduceSync(ctx, records...) { // these are not in the order of our list
		if result.Err != nil {
			failed[result.Record] = result.Err
		}
	}
	sent, problem := len(records), error(nil)
	for i, record := range records {
		if problem = failed[record]; problem != nil {
			sent = i
			break
		}
	}
	if sent > 0 {
		if _, err := db.Exec(ctx, "DELETE FROM outbox WHERE position = ANY($1)", positions[:sent]); err != nil {
			return 0, err
		}
	}
	return sent, problem
}
