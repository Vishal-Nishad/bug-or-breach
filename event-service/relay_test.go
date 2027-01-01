package main

import (
	"context"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

// outbox makes the table as the agent and the approval service do.
func outbox(t *testing.T, store *Store, numbers ...int) {
	t.Helper()
	if _, err := store.db.Exec(t.Context(), `CREATE TABLE IF NOT EXISTS outbox (position bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
		id uuid NOT NULL UNIQUE, destination text NOT NULL, key text NOT NULL, body jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now())`); err != nil {
		t.Fatal(err)
	}
	for _, n := range numbers {
		if _, err := store.db.Exec(t.Context(), `INSERT INTO outbox (id, destination, key, body)
			VALUES (gen_random_uuid(), $1, 'same', jsonb_build_object('n', $2::int))`, actions, n); err != nil {
			t.Fatal(err)
		}
	}
}

func numbers(t *testing.T, brokers []string) string {
	t.Helper()
	var all []string
	for _, r := range everything(t, brokers, actions) {
		if string(r.Key) != "same" || len(r.Headers) != 1 {
			t.Fatalf("%+v", r)
		}
		all = append(all, strings.Trim(string(r.Value), `{} "n:`))
	}
	return strings.Join(all, " ")
}

func startRelay(t *testing.T, brokers []string) (r *Relay, stop func()) {
	t.Helper()
	r, err := newRelay(os.Getenv("TEST_DATABASE_URL"), brokers)
	if err != nil {
		t.Fatal(err)
	}
	r.Every = 20 * time.Millisecond
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() { defer close(done); r.Run(ctx) }()
	stop = func() { cancel(); <-done }
	t.Cleanup(stop)
	return r, stop
}

func untilEmpty(t *testing.T, store *Store) {
	t.Helper()
	for end := time.Now().Add(15 * time.Second); ; time.Sleep(20 * time.Millisecond) {
		var n int
		if err := store.db.QueryRow(t.Context(), "SELECT count(*) FROM outbox").Scan(&n); err != nil {
			t.Fatal(err)
		} else if n == 0 {
			return
		} else if time.Now().After(end) {
			t.Fatalf("%d events are still in the outbox", n)
		}
	}
}

func TestTheRelaySendsInOrderAndOnlyOneWorks(t *testing.T) {
	store, _ := database(t)
	brokers, _ := startKafka(t)
	_, stopFirst := startRelay(t, brokers) // the table does not exist yet, because the other service has not started
	time.Sleep(100 * time.Millisecond)
	var want []string
	for n := range 250 { // more than two batches
		want = append(want, fmt.Sprint(n))
		outbox(t, store, n)
	}
	startRelay(t, brokers)
	untilEmpty(t, store)
	stopFirst() // the second one takes over
	outbox(t, store, 250)
	untilEmpty(t, store)
	if got := numbers(t, brokers); got != strings.Join(want, " ")+" 250" {
		t.Fatalf("got %s", got)
	}
}

func TestWithoutKafkaTheEventsStayInTheOutbox(t *testing.T) {
	store, _ := database(t)
	outbox(t, store, 1, 2)
	r, stop := startRelay(t, []string{"127.0.0.1:1"})
	time.Sleep(500 * time.Millisecond)
	if n, age := testutil.ToFloat64(r.Waiting), testutil.ToFloat64(r.Oldest); n != 2 || age < 0.4 { // still in its first try
		t.Fatalf("%v events wait, the oldest for %v seconds", n, age)
	}
	stop()
	brokers, _ := startKafka(t)
	startRelay(t, brokers)
	untilEmpty(t, store)
	if got := numbers(t, brokers); got != "1 2" {
		t.Fatalf("got %s", got)
	}
}

func TestARelayThatStopsAfterSendingSendsTheSameEventAgain(t *testing.T) {
	store, _ := database(t)
	outbox(t, store, 1)
	if _, err := store.db.Exec(t.Context(), `CREATE OR REPLACE FUNCTION no() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE 'the power is gone'; END $$;
		CREATE TRIGGER no BEFORE DELETE ON outbox FOR EACH STATEMENT EXECUTE FUNCTION no()`); err != nil {
		t.Fatal(err)
	}
	brokers, _ := startKafka(t)
	_, stop := startRelay(t, brokers)
	for end := time.Now().Add(10 * time.Second); len(everything(t, brokers, actions)) == 0 && time.Now().Before(end); {
	}
	stop()
	if _, err := store.db.Exec(t.Context(), "DROP FUNCTION no() CASCADE"); err != nil {
		t.Fatal(err)
	}
	startRelay(t, brokers)
	untilEmpty(t, store)
	if got := strings.ReplaceAll(numbers(t, brokers), " ", ""); len(got) < 2 || strings.Trim(got, "1") != "" {
		t.Fatalf("got %q", got) // the event service ignores the repeats
	}
}
