package main

import (
	"context"
	"log/slog"
	"slices"
	"strconv"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
)

const (
	group       = "event-service"
	maxMessages = 500         // saved together
	maxBytes    = 2 * 1 << 20 // a failed message is a little larger than the original, because of the reason
)

// Reader reads new messages. It saves them first and tells Kafka afterwards. So after a crash some messages come again, and
// the database ignores them. The other way round, they would be lost.
type Reader struct {
	Kafka *kgo.Client
	Saver *Saver
}

func newReader(brokers []string, saver *Saver) (*Reader, error) {
	client, err := kgo.NewClient(
		kgo.SeedBrokers(brokers...),
		kgo.ClientID(group),
		kgo.ConsumerGroup(group),
		kgo.ConsumeTopics(saver.Contract.Topics()...),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()), // the first time, it reads everything that Kafka still has
		kgo.DisableAutoCommit(),
		kgo.BlockRebalanceOnPoll(), // nobody else gets our messages while we save them
		kgo.RecordDeliveryTimeout(10*time.Second),
		kgo.ProducerBatchMaxBytes(maxBytes),
	)
	r := &Reader{Kafka: client, Saver: saver}
	saver.Failed = r.toFailedTopic
	return r, err
}

func (r *Reader) Run(ctx context.Context) {
	defer r.Kafka.CloseAllowingRebalance() // the normal Close waits forever for the end of our last PollRecords
	for {
		fetched := r.Kafka.PollRecords(ctx, maxMessages)
		if ctx.Err() != nil {
			return
		}
		fetched.EachError(func(topic string, partition int32, err error) {
			slog.Warn("cannot read from Kafka", "topic", topic, "partition", partition, "problem", err.Error())
		})
		if records := fetched.Records(); len(records) > 0 {
			if err := r.Saver.Save(ctx, records); err != nil {
				return // we stop in the middle. Kafka does not know it, so these messages come again
			}
			r.done(ctx, records)
		}
		r.Kafka.AllowRebalance()
	}
}

func (r *Reader) done(ctx context.Context, records []*kgo.Record) {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second) // also when we must stop now
	defer cancel()
	if err := r.Kafka.CommitRecords(ctx, records...); err != nil {
		slog.Warn("Kafka does not know what we have saved, so it will come again", "problem", err.Error())
	}
}

// toFailedTopic returns only when Kafka has the message. Until then, the reader does not go on.
func (r *Reader) toFailedTopic(ctx context.Context, bad *kgo.Record, reason string) error {
	for pause := firstPause; ; pause = min(2*pause, longestPause) {
		err := r.Kafka.ProduceSync(ctx, &kgo.Record{Topic: bad.Topic + ".failed", Key: bad.Key, Value: bad.Value,
			Headers: append(slices.Clone(bad.Headers),
				kgo.RecordHeader{Key: "failed-reason", Value: []byte(shorten(reason, 500))},
				kgo.RecordHeader{Key: "failed-partition", Value: []byte(strconv.Itoa(int(bad.Partition)))},
				kgo.RecordHeader{Key: "failed-offset", Value: []byte(strconv.FormatInt(bad.Offset, 10))})}).FirstErr()
		if err == nil {
			return nil
		}
		if ctx.Err() == nil {
			slog.Warn("Kafka does not take a failed message, waiting", "topic", bad.Topic+".failed", "problem", err.Error())
		}
		if err := sleep(ctx, pause); err != nil {
			return err
		}
	}
}

func shorten(text string, length int) string {
	if letters := []rune(text); len(letters) > length {
		return string(letters[:length]) + "…"
	}
	return text
}
