package main

import (
	"context"
	"time"

	"github.com/jackc/pgx/v5"
)

// Login is one try to log in. The account and the network address are hashes with a secret key, so nobody can read them.
type Login struct {
	At      time.Time `json:"at"`
	Outcome string    `json:"outcome"`
	Account string    `json:"account"`
	Source  string    `json:"source"`
	Version string    `json:"app_version"`
}

type Logins struct {
	Logins   []Login `json:"logins"`   // the newest first
	Complete bool    `json:"complete"` // false: there were more, and the oldest are missing here
}

const (
	mostLogins       = 20_000
	longestOfLogins  = 3 * time.Hour
	loginAttemptType = "bugorbreach.login.attempted.v1"
)

func (s *Store) Logins(ctx context.Context, from, to time.Time, limit int) (*Logins, error) {
	rows, _ := s.db.Query(ctx, `
		SELECT at, event #>> '{data,outcome}', event #>> '{data,account}', event #>> '{data,source}',
		       event #>> '{data,app_version}'
		FROM events WHERE type = $1 AND at >= $2 AND at < $3
		ORDER BY at DESC, id LIMIT $4`, loginAttemptType, from, to, limit+1)
	found, err := pgx.CollectRows(rows, pgx.RowToStructByPos[Login])
	if err != nil {
		return nil, err
	}
	return &Logins{Logins: found[:min(limit, len(found))], Complete: len(found) <= limit}, nil
}
