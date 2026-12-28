package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"time"

	"github.com/google/uuid"
)

const (
	maxEvents = 200
	keepKeys  = 24 * time.Hour
)

// Event is something that changed: the traffic split, or a version that started.
type Event struct {
	ID         string    `json:"id,omitempty"` // in Kafka, a receiver uses it to ignore repeats
	At         time.Time `json:"at"`
	Type       string    `json:"type"` // "traffic" or "start"
	Version    string    `json:"version,omitempty"`
	From       *int      `json:"from_percent,omitempty"`
	To         *int      `json:"to_percent,omitempty"`
	By         string    `json:"by,omitempty"` // "human" or "automatic rule"
	ApprovedBy string    `json:"approved_by,omitempty"`
	ProposalID string    `json:"proposal_id,omitempty"`
	Reason     string    `json:"reason,omitempty"`
}

type savedReply struct {
	At      time.Time `json:"at"`
	Request string    `json:"request"` // hash of what was asked with this key
	Reply   Status    `json:"reply"`
}

type state struct {
	V2Percent int                   `json:"v2_percent"`
	Version   int                   `json:"version"`
	Events    []Event               `json:"events"`           // oldest first
	Unsent    []Event               `json:"unsent,omitempty"` // Kafka does not have these yet
	Replies   map[string]savedReply `json:"replies"`
}

// Status is the current split. A caller sends `version` back, to prove it saw the newest split.
type Status struct {
	V2Percent  int    `json:"v2_percent"`
	Version    int    `json:"version"`
	LastChange *Event `json:"last_change"`
}

// Change is one approved request to move traffic.
type Change struct {
	V2Percent       int
	ExpectedVersion int
	ProposalID      string
	ApprovedBy      string
	Key             string // Idempotency-Key
	Rollback        bool
}

var (
	errOldVersion   = errors.New("the split changed since you read it, so read it again and decide again")
	errProposalUsed = errors.New("this proposal was already carried out")
	errKeyReused    = errors.New("this Idempotency-Key was used for a different request")
	errNotApplied   = errors.New("Nginx did not take the new split, so the old split was restored")
)

// Proxy moves the traffic. It returns only when the new split is really active.
type Proxy interface {
	Apply(v2Percent, version int) error
}

type Canary struct {
	changing sync.Mutex // one change at a time, also while we wait for Nginx
	mu       sync.RWMutex
	state    state
	file     string
	proxy    Proxy
	now      func() time.Time
	News     chan struct{} // tells the publisher that there is a new event
}

// NewCanary loads the saved state. The state file is the truth, so the split in Nginx is set from it.
func NewCanary(file string, proxy Proxy) (*Canary, error) {
	c := &Canary{file: file, proxy: proxy, now: time.Now, News: make(chan struct{}, 1), state: state{V2Percent: 10, Version: 1}}
	data, err := os.ReadFile(file)
	switch {
	case errors.Is(err, os.ErrNotExist): // the first start
	case err != nil:
		return nil, err
	default:
		if err := json.Unmarshal(data, &c.state); err != nil {
			return nil, fmt.Errorf("state file is damaged: %w", err)
		}
	}
	if c.state.Replies == nil {
		c.state.Replies = map[string]savedReply{}
	}
	return c, nil
}

func (c *Canary) Status() Status {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.state.status()
}

func (s state) status() Status {
	out := Status{V2Percent: s.V2Percent, Version: s.Version}
	for i := len(s.Events) - 1; i >= 0; i-- {
		if s.Events[i].Type == "traffic" {
			e := s.Events[i]
			out.LastChange = &e
			break
		}
	}
	return out
}

// EventsSince gives the changes after a moment, newest first.
func (c *Canary) EventsSince(t time.Time) []Event {
	c.mu.RLock()
	defer c.mu.RUnlock()
	found := []Event{}
	for i := len(c.state.Events) - 1; i >= 0; i-- {
		if !c.state.Events[i].At.Before(t) {
			found = append(found, c.state.Events[i])
		}
	}
	return found
}

// Do carries out an approved change once. A retry with the same key gets the first answer again.
func (c *Canary) Do(ctx context.Context, ch Change) (status Status, repeated bool, err error) {
	c.changing.Lock()
	defer c.changing.Unlock()

	asked := fingerprint(ch)
	c.mu.RLock()
	old := c.state
	before, seen := c.state.Replies[ch.Key]
	c.mu.RUnlock()

	if seen {
		if before.Request != asked {
			return Status{}, false, errKeyReused
		}
		return before.Reply, true, nil
	}
	for _, e := range old.Events {
		if e.ProposalID == ch.ProposalID && e.Type == "traffic" {
			return Status{}, false, errProposalUsed
		}
	}
	if ch.ExpectedVersion != old.Version {
		return Status{}, false, errOldVersion
	}
	status, err = c.move(ctx, old, ch.V2Percent, Event{By: "human", ApprovedBy: ch.ApprovedBy, ProposalID: ch.ProposalID},
		func(reply Status) (string, savedReply) {
			return ch.Key, savedReply{At: c.now().UTC(), Request: asked, Reply: reply}
		})
	return status, false, err
}

// AutoRollback is the simple rule acting without a human. It does nothing if someone changed the split first.
func (c *Canary) AutoRollback(ctx context.Context, expectedVersion int, reason string) error {
	c.changing.Lock()
	defer c.changing.Unlock()
	c.mu.RLock()
	old := c.state
	c.mu.RUnlock()
	if old.Version != expectedVersion {
		return errOldVersion
	}
	_, err := c.move(ctx, old, 0, Event{By: "automatic rule", Reason: reason}, nil)
	return err
}

// move needs the `changing` lock. It uses ctx only for the trace. A change that has started must finish,
// also when the caller has gone away.
func (c *Canary) move(ctx context.Context, old state, percent int, e Event, remember func(Status) (string, savedReply)) (Status, error) {
	if err := c.apply(ctx, "apply_split", percent, old.Version+1); err != nil {
		if undo := c.apply(ctx, "restore_split", old.V2Percent, old.Version); undo != nil {
			return Status{}, fmt.Errorf("the split is not known now, check Nginx by hand: %w", errors.Join(err, undo))
		}
		return Status{}, fmt.Errorf("%w (%v)", errNotApplied, err)
	}
	from, to := old.V2Percent, percent
	e.At, e.Type, e.From, e.To = c.now().UTC(), "traffic", &from, &to

	return c.update(func(s *state) Status {
		s.V2Percent, s.Version = percent, old.Version+1
		s.add(e)
		reply := s.status()
		if remember != nil {
			key, saved := remember(reply)
			s.Replies[key] = saved
		}
		return reply
	})
}

func (c *Canary) apply(ctx context.Context, step string, percent, version int) error {
	return inSpan(ctx, step, percent, version, func() error { return c.proxy.Apply(percent, version) })
}

// RecordStart remembers that a version started. Seeing the same start again changes nothing.
func (c *Canary) RecordStart(version string, at time.Time) error {
	at = at.UTC().Truncate(time.Second)
	c.mu.RLock()
	for _, e := range c.state.Events {
		if e.Type == "start" && e.Version == version && e.At.Equal(at) {
			c.mu.RUnlock()
			return nil
		}
	}
	c.mu.RUnlock()
	_, err := c.update(func(s *state) Status {
		s.add(Event{At: at, Type: "start", Version: version})
		return Status{}
	})
	return err
}

// Unsent gives the events that Kafka does not have yet, oldest first.
func (c *Canary) Unsent() []Event {
	c.mu.RLock()
	defer c.mu.RUnlock()
	return slices.Clone(c.state.Unsent)
}

// Sent forgets an event that Kafka has now.
func (c *Canary) Sent(id string) error {
	_, err := c.update(func(s *state) Status {
		s.Unsent = slices.DeleteFunc(slices.Clone(s.Unsent), func(e Event) bool { return e.ID == id })
		return Status{}
	})
	return err
}

func (s *state) add(e Event) {
	e.ID = uuid.NewString()
	s.Unsent = append(slices.Clone(s.Unsent), e)
	// A start is noticed a little later than it happened, so put it in the right place
	i := len(s.Events)
	for i > 0 && s.Events[i-1].At.After(e.At) {
		i--
	}
	events := append([]Event{}, s.Events[:i]...)
	events = append(append(events, e), s.Events[i:]...)
	s.Events = events[max(0, len(events)-maxEvents):]
}

// update changes a copy, saves it, and only then uses it. A failed save changes nothing in memory.
func (c *Canary) update(change func(*state) Status) (Status, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	next := c.state
	next.Replies = map[string]savedReply{}
	for key, r := range c.state.Replies {
		if c.now().Sub(r.At) < keepKeys {
			next.Replies[key] = r
		}
	}
	reply := change(&next)
	data, err := json.MarshalIndent(next, "", "  ")
	if err != nil {
		return Status{}, err
	}
	if err := writeFile(c.file, data); err != nil {
		return Status{}, fmt.Errorf("the change was made but could not be saved: %w", err)
	}
	c.state = next
	if len(next.Unsent) > 0 {
		select {
		case c.News <- struct{}{}:
		default: // the publisher already knows
		}
	}
	return reply, nil
}

// writeFile replaces a file in one step, so a reader or a crash never sees half of it.
func writeFile(path string, data []byte) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".new-*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())
	if _, err = tmp.Write(data); err == nil {
		err = tmp.Sync()
	}
	if closed := tmp.Close(); err == nil {
		err = closed
	}
	if err == nil {
		err = os.Chmod(tmp.Name(), 0o644) // Nginx reads it as another user
	}
	if err != nil {
		return err
	}
	return os.Rename(tmp.Name(), path)
}

func fingerprint(ch Change) string {
	ch.Key = ""
	data, _ := json.Marshal(ch)
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}
