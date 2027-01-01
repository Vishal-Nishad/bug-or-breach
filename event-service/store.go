package main

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

// The database remembers each event by its source and its ID. Together they are unique, as the CloudEvents standard says.
// So a repeated event changes nothing, and one that arrives late or in a wrong order is no problem either:
// a timeline is sorted when somebody reads it.
const tables = `
CREATE TABLE IF NOT EXISTS events (
    source      text NOT NULL,
    id          uuid NOT NULL,
    type        text NOT NULL,
    at          timestamptz NOT NULL,   -- when it happened
    incident_id uuid,
    proposal_id text,
    event       jsonb NOT NULL,         -- all of it, as it came
    saved_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, id)
);
CREATE INDEX IF NOT EXISTS events_incident ON events (incident_id) WHERE incident_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS events_proposal ON events (proposal_id) WHERE proposal_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS events_type ON events (type, at);
`

// What happened to an event. These are also the words in the metrics.
const (
	isNew      = "new"
	isRepeated = "repeated"
	isFailed   = "failed"
	isAnother  = "another event has this ID already" // the sender has a bug, so nobody may lose this event silently
)

const saveEvent = `
WITH saved AS (
    INSERT INTO events (source, id, type, at, incident_id, proposal_id, event) VALUES ($1, $2, $3, $4, $5, $6, $7)
    ON CONFLICT (source, id) DO NOTHING RETURNING 1
)
SELECT CASE WHEN EXISTS (SELECT 1 FROM saved) THEN '` + isNew + `'
            WHEN (SELECT event <> $7 FROM events WHERE source = $1 AND id = $2) THEN '` + isAnother + `'
            ELSE '` + isRepeated + `' END`

type Store struct{ db *pgxpool.Pool }

func (s *Store) Setup(ctx context.Context) error {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	_, err := s.db.Exec(ctx, tables)
	return err
}

// Save saves all of them or none, and says for each one what happened.
func (s *Store) Save(ctx context.Context, events []Event) ([]string, error) {
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	results := make([]string, len(events))
	err := pgx.BeginFunc(ctx, s.db, func(tx pgx.Tx) error {
		batch := &pgx.Batch{}
		for i, e := range events {
			batch.Queue(saveEvent, e.Source, e.ID, e.Type, e.At, e.IncidentID, e.ProposalID, json.RawMessage(e.JSON)).
				QueryRow(func(row pgx.Row) error { return row.Scan(&results[i]) })
		}
		return tx.SendBatch(ctx, batch).Close()
	})
	return results, err
}

// databaseProblem says that the database cannot save anything now, whatever the message is. Without an answer, it is away.
// With one, the first two letters of its code say what kind of problem it is.
func databaseProblem(err error) bool {
	var refused *pgconn.PgError
	if !errors.As(err, &refused) {
		return true
	}
	switch refused.Code[:2] {
	case "08", "28", "3D": // no connection, wrong login, no such database
		return true
	case "25", "42": // read-only, or the table or the right to use it is missing
		return true
	case "53", "57", "58": // out of memory, disk or connections, shutting down, a problem of the computer
		return true
	}
	return false
}
