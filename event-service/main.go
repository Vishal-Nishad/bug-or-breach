// The event service reads the events of all other services from Kafka, saves each one once, and shows the timeline of an
// incident. It can read an old incident again.
//
//	event-service serve                  read events, and answer on port 8000
//	event-service replay [incident id]   read old events once more, of one incident or all
//	event-service relay                  send the outbox of another service to Kafka
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus"
)

func main() {
	command, more := "", []string(nil)
	if len(os.Args) > 1 {
		command, more = os.Args[1], os.Args[2:]
	}
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr, nil)))
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	var err error
	switch command {
	case "serve":
		err = serveEvents(ctx)
	case "relay":
		err = serveRelay(ctx)
	case "replay":
		err = replay(ctx, more)
	case "health": // used by Docker, because the image has no other programs
		var reply *http.Response
		if reply, err = (&http.Client{Timeout: 2 * time.Second}).Get("http://127.0.0.1:8000/health"); err == nil && reply.StatusCode != http.StatusOK {
			err = errors.New(reply.Status)
		}
	default:
		err = errors.New("use serve, relay or replay")
	}
	if err != nil {
		slog.Error("stopped", "problem", err.Error())
		os.Exit(1)
	}
}

// settings reads what all commands need. A missing one stops the start.
func settings(names ...string) (map[string]string, error) {
	found := map[string]string{}
	for _, name := range names {
		if found[name] = os.Getenv(name); found[name] == "" {
			return nil, errors.New(name + " is empty")
		}
	}
	return found, nil
}

func newSaverFromEnv(ctx context.Context) (*Saver, []string, error) {
	env, err := settings("DATABASE_URL", "KAFKA_BROKERS", "CONTRACT")
	if err != nil {
		return nil, nil, err
	}
	contract, err := LoadContract(env["CONTRACT"])
	if err != nil {
		return nil, nil, err
	}
	db, err := pgxpool.New(ctx, env["DATABASE_URL"]) // it connects when somebody needs it
	if err != nil {
		return nil, nil, err
	}
	return &Saver{Contract: contract, Store: &Store{db}, Pause: firstPause}, strings.Split(env["KAFKA_BROKERS"], ","), nil
}

func serveEvents(ctx context.Context) error {
	saver, brokers, err := newSaverFromEnv(ctx)
	if err != nil {
		return err
	}
	defer saver.Store.db.Close()
	messages := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "event_service_messages_total",
		Help: "Messages from Kafka. new: saved, repeated: we had it already, failed: moved to the .failed topic"}, []string{"topic", "result"})
	for _, topic := range saver.Contract.Topics() { // so that a zero is a zero, and not a missing number
		for _, result := range []string{isNew, isRepeated, isFailed} {
			messages.WithLabelValues(topic, result)
		}
	}
	saver.Count = func(topic, result string) { messages.WithLabelValues(topic, result).Inc() }
	reader, err := newReader(brokers, saver)
	if err != nil {
		return err
	}
	if err := saver.Store.Setup(ctx); err != nil { // the reader tries it again
		slog.Warn("the database is not ready", "problem", err.Error())
	}
	return serve(ctx, newAPI(saver.Store, newMetrics(messages)), reader.Run)
}

func serveRelay(ctx context.Context) error {
	env, err := settings("DATABASE_URL", "KAFKA_BROKERS")
	if err != nil {
		return err
	}
	relay, err := newRelay(env["DATABASE_URL"], strings.Split(env["KAFKA_BROKERS"], ","))
	if err != nil {
		return err
	}
	return serve(ctx, basicAPI(newMetrics(relay.Waiting, relay.Oldest)), relay.Run)
}

func replay(ctx context.Context, more []string) error {
	incident := ""
	if len(more) > 0 {
		if incident = more[0]; !uuid.MatchString(incident) {
			return errors.New("give the ID of an incident, or nothing for all events")
		}
	}
	saver, brokers, err := newSaverFromEnv(ctx)
	if err != nil {
		return err
	}
	defer saver.Store.db.Close()
	if err := saver.Store.Setup(ctx); err != nil {
		return err
	}
	start := time.Now()
	counts, err := Replay(ctx, brokers, saver, incident)
	if err != nil {
		return err
	}
	fmt.Printf("%d events were missing and are saved now. %d were there already. %d cannot be saved. %.1f seconds.\n",
		counts[isNew], counts[isRepeated], counts[isFailed], time.Since(start).Seconds())
	return nil
}

// serve answers requests and does the work, until ctx ends. Then both finish what they have started.
func serve(ctx context.Context, handler http.Handler, work func(context.Context)) error {
	listener, err := net.Listen("tcp", ":8000")
	if err != nil {
		return err
	}
	server := &http.Server{Handler: handler, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 30 * time.Second}
	stopped := make(chan struct{})
	go func() {
		defer close(stopped)
		work(ctx)
		wait, cancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
		defer cancel()
		_ = server.Shutdown(wait)
	}()
	slog.Info("ready")
	if err := server.Serve(listener); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	<-stopped // Serve returns when Shutdown starts, not when it is done
	return nil
}
