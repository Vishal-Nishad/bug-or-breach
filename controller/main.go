// The canary controller splits traffic between booking v1 and v2, and rolls back a bad release.
package main

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"
)

func env(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "-health" { // used by Docker, because the image has no other programs
		reply, err := (&http.Client{Timeout: 2 * time.Second}).Get("http://127.0.0.1:8000/health")
		if err != nil || reply.StatusCode != http.StatusOK {
			os.Exit(1)
		}
		return
	}
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stdout, nil)))
	if err := run(); err != nil {
		slog.Error("stopped", "problem", err.Error())
		os.Exit(1)
	}
}

func run() error {
	mode, token := env("CANARY_MODE", "advisory"), os.Getenv("CONTROLLER_TOKEN")
	if mode != "auto" && mode != "advisory" {
		return errors.New("CANARY_MODE must be auto or advisory")
	}
	if token == "" {
		return errors.New("CONTROLLER_TOKEN is empty")
	}
	every, err := time.ParseDuration(env("CHECK_EVERY", "30s"))
	if err != nil {
		return err
	}

	stopTracing, err := startTracing(context.Background())
	if err != nil {
		return err
	}
	defer stopTracing() // after `serve`, so the spans of the last change are sent too

	client := &http.Client{Timeout: 5 * time.Second}
	nginx := Nginx{Dir: env("SPLIT_DIR", "/split"), URL: env("NGINX_URL", "http://nginx:8081"),
		Timeout: 10 * time.Second, HTTP: client}
	canary, err := NewCanary(env("STATE_FILE", "/state/canary.json"), nginx)
	if err != nil {
		return err
	}
	// Nginx waits for this file before it starts, so we cannot wait for Nginx here
	now := canary.Status()
	if err := nginx.Write(now.V2Percent, now.Version); err != nil {
		return err
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	rule := &Rule{Mode: mode, Prometheus: env("PROMETHEUS_URL", "http://prometheus:9090"), HTTP: client, Canary: canary}
	go rule.Run(ctx, every)
	if brokers := os.Getenv("KAFKA_BROKERS"); brokers != "" {
		publisher, err := newPublisher(canary, strings.Split(brokers, ","))
		if err != nil {
			return err
		}
		go publisher.Run(ctx, 30*time.Second)
	}

	server := &http.Server{Handler: newAPI(canary, rule, token),
		ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 40 * time.Second}
	listener, err := net.Listen("tcp", ":8000")
	if err != nil {
		return err
	}
	slog.Info("started", "mode", mode, "v2_percent", now.V2Percent, "version", now.Version)
	return serve(ctx, server, listener)
}

// serve answers until ctx ends. Then it lets a running change finish, so Nginx and the saved state agree.
func serve(ctx context.Context, server *http.Server, listener net.Listener) error {
	finished := make(chan struct{})
	go func() {
		defer close(finished)
		<-ctx.Done()
		wait, cancel := context.WithTimeout(context.Background(), 25*time.Second)
		defer cancel()
		_ = server.Shutdown(wait)
	}()
	if err := server.Serve(listener); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	<-finished // Serve returns when Shutdown starts, not when it is done
	return nil
}
