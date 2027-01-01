package main

import (
	"context"
	"errors"
	"log/slog"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/twmb/franz-go/pkg/kgo"
)

const (
	maxTries     = 3
	firstPause   = time.Second
	longestPause = 30 * time.Second
)

// Saver puts messages into the database, each event once. There are three kinds of problems:
//
//   - The message has the wrong format. Trying again never helps, so it fails at once.
//   - The database refuses this message. That can be temporary, so there are 3 tries.
//   - The database is away. Then we wait, however long it takes. Otherwise every good message would fail too.
type Saver struct {
	Contract *Contract
	Store    *Store
	Wanted   func(Event) bool                                              // nil: all of them
	Failed   func(ctx context.Context, r *kgo.Record, reason string) error // where a message goes that cannot be saved
	Count    func(topic, result string)
	Pause    time.Duration // before the second try. After each further problem it is twice as long
}

type message struct {
	record *kgo.Record
	event  Event
}

// Save returns when every message is saved or has failed. It gives an error only if ctx ends before that.
func (s *Saver) Save(ctx context.Context, records []*kgo.Record) error {
	var good []message
	for _, r := range records {
		event, err := s.Contract.Read(r.Topic, r.Value)
		if err != nil {
			if err := s.giveUp(ctx, r, err.Error()); err != nil {
				return err
			}
		} else if s.Wanted == nil || s.Wanted(event) {
			good = append(good, message{r, event})
		}
	}
	return s.save(ctx, good)
}

func (s *Saver) save(ctx context.Context, messages []message) error {
	if len(messages) == 0 {
		return nil
	}
	events := make([]Event, len(messages))
	for i, m := range messages {
		events[i] = m.event
	}
	pause := s.Pause
	for tries := 0; ; {
		results, err := s.Store.Save(ctx, events)
		switch {
		case err == nil:
			for i, m := range messages {
				if results[i] == isAnother {
					if err := s.giveUp(ctx, m.record, isAnother); err != nil {
						return err
					}
					continue
				}
				s.Count(m.record.Topic, results[i])
			}
			return nil
		case ctx.Err() != nil:
			return ctx.Err()
		case databaseProblem(err):
			slog.Warn("the database is not ready, waiting", "messages", len(messages), "problem", err.Error())
		case len(messages) > 1: // one of them is the problem. Alone, it cannot stop the others
			for i := range messages {
				if err := s.save(ctx, messages[i:i+1]); err != nil {
					return err
				}
			}
			return nil
		default:
			if tries++; tries == maxTries {
				return s.giveUp(ctx, messages[0].record, "the database refuses it: "+withoutValues(err))
			}
		}
		if err := sleep(ctx, pause); err != nil {
			return err
		}
		pause = min(2*pause, longestPause)
		if databaseProblem(err) {
			_ = s.Store.Setup(ctx) // it may be a new and empty database
		}
	}
}

func (s *Saver) giveUp(ctx context.Context, r *kgo.Record, reason string) error {
	slog.Warn("message failed", "topic", r.Topic, "partition", r.Partition, "offset", r.Offset, "reason", reason)
	if err := s.Failed(ctx, r, reason); err != nil {
		return err
	}
	s.Count(r.Topic, isFailed)
	return nil
}

// withoutValues leaves out the details, because Postgres puts parts of the message into them.
func withoutValues(err error) string {
	var refused *pgconn.PgError
	if errors.As(err, &refused) {
		return refused.Message + " (" + refused.Code + ")"
	}
	return "unknown problem"
}

func sleep(ctx context.Context, d time.Duration) error {
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(d):
		return nil
	}
}
