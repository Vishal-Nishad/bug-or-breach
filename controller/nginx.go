package main

import (
	"fmt"
	"io"
	"net/http"
	"path/filepath"
	"strings"
	"time"
)

// servers gives the Nginx lines for each allowed v2 share. `weight=0` is not valid in Nginx, so 0 is `down`.
var servers = map[int][2]string{
	0:   {"weight=1", "down"},
	10:  {"weight=9", "weight=1"},
	25:  {"weight=3", "weight=1"},
	50:  {"weight=1", "weight=1"},
	100: {"down", "weight=1"},
}

// Nginx changes the split through a file. A small loop in the Nginx container reloads it,
// so the controller needs no access to Docker.
type Nginx struct {
	Dir     string // shared with the Nginx container
	URL     string // Nginx answers here with the split it is really using
	Timeout time.Duration
	HTTP    *http.Client
}

func (n Nginx) Write(v2Percent, version int) error {
	w, ok := servers[v2Percent]
	if !ok {
		return fmt.Errorf("%d is not an allowed share", v2Percent)
	}
	return writeFile(filepath.Join(n.Dir, "split.conf"), fmt.Appendf(nil, `# Written by the canary controller. Do not edit by hand.
upstream booking_api {
    zone booking_api 64k;
    server app:8000 %s resolve;
    server app-v2:8000 %s resolve;
    keepalive 32;
}

# Tells the controller which split is active. This port is not published.
server {
    listen 8081;
    location = /split {
        default_type text/plain;
        return 200 "%s";
    }
}
`, w[0], w[1], name(v2Percent, version)))
}

// Apply writes the split and waits until Nginx says it is using it.
func (n Nginx) Apply(v2Percent, version int) error {
	if err := n.Write(v2Percent, version); err != nil {
		return err
	}
	want, last := name(v2Percent, version), "no answer"
	confirmed := 0
	for end := time.Now().Add(n.Timeout); time.Now().Before(end); time.Sleep(100 * time.Millisecond) {
		last = n.active()
		if last != want {
			confirmed = 0
			continue
		}
		// During a reload, an old worker can still answer next to a new one
		if confirmed++; confirmed == 3 {
			return nil
		}
	}
	return fmt.Errorf("wanted split %s, but Nginx says %q", want, last)
}

func (n Nginx) active() string {
	reply, err := n.HTTP.Get(n.URL + "/split")
	if err != nil {
		return "no answer"
	}
	defer reply.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(reply.Body, 100))
	return strings.TrimSpace(string(body))
}

func name(v2Percent, version int) string { return fmt.Sprintf("v%d-%d%%", version, v2Percent) }
