package main

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
)

var errNotFound = errors.New("there is no such incident")

// Incident is one line of the list, and the head of a timeline.
type Incident struct {
	ID        string     `json:"incident_id"`
	OpenedAt  time.Time  `json:"opened_at"`
	ClosedAt  *time.Time `json:"closed_at"` // nil: the agent still works on it, or its last event has not arrived
	Cause     *string    `json:"root_cause"`
	Component *string    `json:"component"`
	Action    *string    `json:"action"`
	Outcome   *string    `json:"outcome"`
}

type Happened struct {
	At     time.Time       `json:"at"`
	Source string          `json:"source"`
	Type   string          `json:"type"`
	Data   json.RawMessage `json:"data"`
}

// Minute has the new bookings of one minute. A minute without any booking is not in the list.
type Minute struct {
	At time.Time `json:"minute"`
	V1 int       `json:"v1"`
	V2 int       `json:"v2"`
}

type Timeline struct {
	Incident
	From     time.Time  `json:"from"`
	To       time.Time  `json:"to"`
	Events   []Happened `json:"events"`
	Bookings []Minute   `json:"new_bookings"`
}

const incidents = `
SELECT incident_id::text, min(at) AS opened,
       max(at) FILTER (WHERE type = 'bugorbreach.incident.closed.v1') AS closed,
       max(event #>> '{data,root_cause}'), max(event #>> '{data,component}'), max(event #>> '{data,action}'),
       max(event #>> '{data,outcome}')
FROM events WHERE incident_id IS NOT NULL `

// The cause of a failure is often a change shortly before it. So the timeline starts 30 minutes before the alert.
// If the last event is missing, it ends after 2 hours.
const contextBefore, longestIncident = 30 * time.Minute, 2 * time.Hour

func (s *Store) Incidents(ctx context.Context, limit int) ([]Incident, error) {
	rows, _ := s.db.Query(ctx, incidents+"GROUP BY incident_id ORDER BY opened DESC, incident_id LIMIT $1", limit)
	return pgx.CollectRows(rows, pgx.RowToStructByPos[Incident])
}

func (s *Store) Timeline(ctx context.Context, id string) (*Timeline, error) {
	rows, _ := s.db.Query(ctx, incidents+"AND incident_id = $1 GROUP BY incident_id", id)
	found, err := pgx.CollectExactlyOneRow(rows, pgx.RowToStructByPos[Incident])
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, errNotFound
	} else if err != nil {
		return nil, err
	}
	t := &Timeline{Incident: found, From: found.OpenedAt.Add(-contextBefore), To: found.OpenedAt.Add(longestIncident)}
	if found.ClosedAt != nil {
		t.To = *found.ClosedAt
	} else if now := time.Now(); now.Before(t.To) {
		t.To = now
	}

	// The events of this incident and of its proposals, and what changed in the system around that time
	rows, _ = s.db.Query(ctx, `
		SELECT at, source, type, event -> 'data' FROM events
		WHERE incident_id = $1
		   OR proposal_id IN (SELECT proposal_id FROM events WHERE incident_id = $1 AND proposal_id IS NOT NULL)
		   OR (type IN ('bugorbreach.release.started.v1', 'bugorbreach.traffic.changed.v1') AND at BETWEEN $2 AND $3)
		ORDER BY at, source, id`, id, t.From, t.To)
	if t.Events, err = pgx.CollectRows(rows, pgx.RowToStructByPos[Happened]); err != nil {
		return nil, err
	}
	rows, _ = s.db.Query(ctx, `
		SELECT date_trunc('minute', at) AS minute, count(*) FILTER (WHERE event #>> '{data,app_version}' = 'v1'),
		       count(*) FILTER (WHERE event #>> '{data,app_version}' = 'v2')
		FROM events WHERE type = 'bugorbreach.booking.created.v1' AND at BETWEEN $1 AND $2
		GROUP BY minute ORDER BY minute`, t.From, t.To)
	t.Bookings, err = pgx.CollectRows(rows, pgx.RowToStructByPos[Minute])
	return t, err
}

// belongsTo gives the question "is this event a part of the timeline?" for a replay.
func (t *Timeline) belongsTo() func(Event) bool {
	proposals := map[string]bool{}
	for _, e := range t.Events {
		var data struct {
			IncidentID string `json:"incident_id"`
			ProposalID string `json:"proposal_id"`
		}
		if json.Unmarshal(e.Data, &data) == nil && data.IncidentID == t.ID && data.ProposalID != "" {
			proposals[data.ProposalID] = true
		}
	}
	return func(e Event) bool {
		return e.IncidentID != nil && *e.IncidentID == t.ID || e.ProposalID != nil && proposals[*e.ProposalID] ||
			!e.At.Before(t.From) && !e.At.After(t.To)
	}
}
