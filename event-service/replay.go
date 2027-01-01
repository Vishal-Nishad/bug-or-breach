package main

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"
)

// Replay reads old messages from Kafka once more and saves them like new ones. What is in the database already stays as it
// is, so it can run again and again, also while the reader works. It writes only to our own table: it sends nothing to
// Kafka, so no email and no change of the traffic can come from it.
//
// With the ID of an incident, it takes only what belongs to its timeline. Without one, it takes everything.
func Replay(ctx context.Context, brokers []string, saver *Saver, incident string) (map[string]int, error) {
	counts := map[string]int{}
	saver.Count = func(_, result string) { counts[result]++ }
	// The reader has put it into the .failed topic already, so it is only counted here
	saver.Failed = func(context.Context, *kgo.Record, string) error { return nil }
	start := time.UnixMilli(0)
	if incident != "" {
		timeline, err := saver.Store.Timeline(ctx, incident)
		if err != nil {
			return nil, err
		}
		start, saver.Wanted = timeline.From, timeline.belongsTo()
	}

	client, err := kgo.NewClient(kgo.SeedBrokers(brokers...), kgo.ClientID(group+"-replay"))
	if err != nil {
		return nil, err
	}
	defer client.Close()
	// A message can reach Kafka long after the event, for example when Kafka was away. It can never come before it. So we
	// may skip what came before the start, but we must read until the end
	admin, topics := kadm.NewClient(client), saver.Contract.Topics()
	from, err := admin.ListOffsetsAfterMilli(ctx, start.UnixMilli(), topics...)
	if err = errors.Join(err, from.Error()); err != nil {
		return nil, err
	}
	end, err := admin.ListEndOffsets(ctx, topics...)
	if err = errors.Join(err, end.Error()); err != nil {
		return nil, err
	}
	open, offsets := map[string]map[int32]int64{}, map[string]map[int32]kgo.Offset{} // the last offset, and the first
	left := 0
	end.Each(func(last kadm.ListedOffset) {
		first, _ := from.Lookup(last.Topic, last.Partition)
		if first.Offset >= last.Offset {
			return
		}
		if open[last.Topic] == nil {
			open[last.Topic], offsets[last.Topic] = map[int32]int64{}, map[int32]kgo.Offset{}
		}
		open[last.Topic][last.Partition], offsets[last.Topic][last.Partition] = last.Offset-1, kgo.NewOffset().At(first.Offset)
		left++
	})
	client.AddConsumePartitions(offsets)

	for left > 0 {
		wait, cancel := context.WithTimeout(ctx, time.Minute)
		fetched := client.PollRecords(wait, maxMessages)
		cancel()
		if err := fetched.Err(); err != nil {
			return counts, fmt.Errorf("cannot read from Kafka: %w", err)
		}
		var old []*kgo.Record
		for _, r := range fetched.Records() {
			last := open[r.Topic][r.Partition]
			if r.Offset <= last { // the rest is new, and the reader takes care of it
				old = append(old, r)
			}
			if r.Offset == last {
				left--
			}
		}
		if err := saver.Save(ctx, old); err != nil {
			return counts, err
		}
	}
	return counts, nil
}
