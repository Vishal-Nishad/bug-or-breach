package main

import (
	"context"
	"fmt"
	"net"
	"os"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/twmb/franz-go/pkg/kgo"
)

// database gives an empty, real Postgres. While `away` is true, nobody can connect.
func database(t *testing.T) (store *Store, away *atomic.Bool) {
	t.Helper()
	config, err := pgxpool.ParseConfig(os.Getenv("TEST_DATABASE_URL"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(config.ConnConfig.Database, "test") {
		t.Fatal("Tests delete all data, so TEST_DATABASE_URL must name a database with 'test' in it")
	}
	away = &atomic.Bool{}
	config.ConnConfig.DialFunc = func(ctx context.Context, network, address string) (net.Conn, error) {
		if away.Load() {
			return nil, fmt.Errorf("the database is away")
		}
		return (&net.Dialer{}).DialContext(ctx, network, address)
	}
	db, err := pgxpool.NewWithConfig(t.Context(), config)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	store = &Store{db}
	if _, err := db.Exec(t.Context(), "DROP TABLE IF EXISTS events, outbox"); err != nil {
		t.Fatal(err)
	}
	if err := store.Setup(t.Context()); err != nil {
		t.Fatal(err)
	}
	return store, away
}

func (s *Store) count(t *testing.T) (n int) {
	t.Helper()
	if err := s.db.QueryRow(t.Context(), "SELECT count(*) FROM events").Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

// testSaver remembers what failed and what was counted.
type testSaver struct {
	*Saver
	mu      sync.Mutex
	failed  []string // the reasons
	results map[string]int
}

func newSaver(t *testing.T, store *Store) *testSaver {
	s := &testSaver{results: map[string]int{}}
	s.Saver = &Saver{Contract: contract(t), Store: store, Pause: 10 * time.Millisecond,
		Failed: func(_ context.Context, _ *kgo.Record, reason string) error {
			s.mu.Lock()
			defer s.mu.Unlock()
			s.failed = append(s.failed, reason)
			return nil
		},
		Count: func(_, result string) {
			s.mu.Lock()
			defer s.mu.Unlock()
			s.results[result]++
		}}
	return s
}

func (s *testSaver) want(t *testing.T, results map[string]int) {
	t.Helper()
	s.mu.Lock()
	defer s.mu.Unlock()
	if fmt.Sprint(s.results) != fmt.Sprint(results) {
		t.Fatalf("got %v, want %v. Failed: %q", s.results, results, s.failed)
	}
}

func records(topic string, values ...[]byte) (all []*kgo.Record) {
	for i, value := range values {
		all = append(all, &kgo.Record{Topic: topic, Offset: int64(i), Value: value})
	}
	return all
}

func TestARepeatedEventIsSavedOnce(t *testing.T) {
	store, _ := database(t)
	s := newSaver(t, store)
	one, two := booking("created", noon, "v1"), booking("created", noon, "v2")
	for range 2 {
		if err := s.Save(t.Context(), records(bookings, one, two, one)); err != nil {
			t.Fatal(err)
		}
	}
	s.want(t, map[string]int{isNew: 2, isRepeated: 4})
	if n := store.count(t); n != 2 {
		t.Fatalf("%d rows", n)
	}
}

func TestManyReadersAtTheSameTimeSaveEachEventOnce(t *testing.T) {
	store, _ := database(t)
	s := newSaver(t, store)
	var values [][]byte
	for i := range 200 {
		values = append(values, booking("created", noon.Add(time.Duration(i)*time.Second), "v1"))
	}
	var readers sync.WaitGroup
	for range 8 {
		readers.Go(func() {
			if err := s.Save(t.Context(), records(bookings, values...)); err != nil {
				t.Error(err)
			}
		})
	}
	readers.Wait()
	s.want(t, map[string]int{isNew: 200, isRepeated: 7 * 200})
	if n := store.count(t); n != 200 {
		t.Fatalf("%d rows", n)
	}
}

func TestADifferentEventWithAUsedIDIsNotLost(t *testing.T) {
	store, _ := database(t)
	s := newSaver(t, store)
	first := booking("created", noon, "v1")
	second := []byte(strings.Replace(string(first), `"unit_id": 5`, `"unit_id": 6`, 1))
	if err := s.Save(t.Context(), records(bookings, first, second)); err != nil {
		t.Fatal(err)
	}
	s.want(t, map[string]int{isNew: 1, isFailed: 1})
	if s.failed[0] != isAnother {
		t.Fatal(s.failed)
	}
}

func TestABadMessageDoesNotStopTheOthers(t *testing.T) {
	store, _ := database(t)
	s := newSaver(t, store)
	good := func() []byte { return booking("created", noon, "v1") }
	// It has the right format, but Postgres cannot save this character
	refused := []byte(strings.Replace(string(good()), "confirmed", `Anna\u0000Berg`, 1))
	if err := s.Save(t.Context(), records(bookings, good(), []byte("hello"), good(), refused, good())); err != nil {
		t.Fatal(err)
	}
	s.want(t, map[string]int{isNew: 3, isFailed: 2})
	slices.Sort(s.failed)
	if s.failed[0] != "the database refuses it: unsupported Unicode escape sequence (22P05)" || s.failed[1] != "this is not JSON" {
		t.Fatalf("%q", s.failed)
	}
}

func TestWithoutTheDatabaseItWaitsAndNothingFails(t *testing.T) {
	store, away := database(t)
	s := newSaver(t, store)
	away.Store(true)
	store.db.Reset() // the open connections are lost too
	saved := make(chan error)
	go func() {
		saved <- s.Save(t.Context(), records(bookings, booking("created", noon, "v1"), booking("created", noon, "v2")))
	}()
	select {
	case <-saved:
		t.Fatal("it did not wait")
	case <-time.After(400 * time.Millisecond): // more than 3 tries
	}
	s.want(t, map[string]int{})
	away.Store(false)
	if err := <-saved; err != nil {
		t.Fatal(err)
	}
	s.want(t, map[string]int{isNew: 2})
}

func TestANewAndEmptyDatabaseIsNoProblem(t *testing.T) {
	store, _ := database(t)
	if _, err := store.db.Exec(t.Context(), "DROP TABLE events"); err != nil {
		t.Fatal(err)
	}
	s := newSaver(t, store)
	if err := s.Save(t.Context(), records(bookings, booking("created", noon, "v1"))); err != nil {
		t.Fatal(err)
	}
	s.want(t, map[string]int{isNew: 1})
}

func TestItStopsAtOnceWhenItMust(t *testing.T) {
	store, away := database(t)
	away.Store(true)
	store.db.Reset()
	s := newSaver(t, store)
	s.Pause = time.Hour
	ctx, stop := context.WithTimeout(t.Context(), 200*time.Millisecond)
	defer stop()
	if err := s.Save(ctx, records(bookings, booking("created", noon, "v1"))); err == nil {
		t.Fatal("it must say that nothing was saved")
	}
	s.want(t, map[string]int{})
}
