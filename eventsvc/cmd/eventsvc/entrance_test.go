package main

import (
	"context"
	"crypto/tls"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
	"time"
)

// entranceStartedAddr finds the bound address of the LiveKit entrance.
var entranceStartedAddr = regexp.MustCompile(`LiveKit entrance started" addr=(\S+)`)

func TestRunServesEntranceOverTLS(t *testing.T) {
	venue := newTestVenue(t)
	_, listener, logs := startVenue(t, venue)
	base := "https://" + waitForAddr(t, logs, entranceStartedAddr)
	client := &http.Client{Transport: venue.transport(), Timeout: 15 * time.Second}

	for path, want := range map[string]int{
		"/rtc":          http.StatusUnauthorized,
		"/rtc/validate": http.StatusUnauthorized,
		"/v0/venue-ca":  http.StatusNotFound,
		"/v0/events":    http.StatusNotFound,
	} {
		response, err := client.Get(base + path)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		_ = response.Body.Close()
		if response.StatusCode != want {
			t.Errorf("GET %s: got status %d, want %d", path, response.StatusCode, want)
		}
	}
	response, err := client.Get(listener.baseURL + "/rtc")
	if err != nil {
		t.Fatalf("GET /rtc on the listener API: %v", err)
	}
	_ = response.Body.Close()
	if response.StatusCode != http.StatusNotFound {
		t.Errorf("the listener API answers /rtc with status %d, want 404", response.StatusCode)
	}
}

// transport trusts only the venue authority. It keeps no spare connection,
// because the server waits for an unused one at shutdown.
func (v testVenue) transport() *http.Transport {
	return &http.Transport{
		TLSClientConfig:   &tls.Config{RootCAs: v.pool(), MinVersion: tls.VersionTLS13},
		DisableKeepAlives: true,
	}
}

func TestEntranceServerRefusesPlainHTTPOffLoopback(t *testing.T) {
	args := append(listenerArgs(t, writeSecret(t, testSecret, 0o600)), "-livekit-entrance-addr", "0.0.0.0:0")
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	cfg, err := parseConfig(args, io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	authority, err := loadVenueAuthority(cfg)
	if err != nil {
		t.Fatalf("loadVenueAuthority: %v", err)
	}
	service, err := newService(cfg, testSecret, authority, logger)
	if err != nil {
		t.Fatalf("newService: %v", err)
	}
	servers, err := newServers(cfg, authority, service, logger)
	if err == nil {
		closeServers(servers)
		t.Fatal("a plain HTTP entrance on every interface was accepted")
	}
	if !strings.Contains(err.Error(), "LiveKit entrance") || !strings.Contains(err.Error(), "TLS") {
		t.Fatalf("error %q does not name the entrance and the missing TLS files", err)
	}
}

// http.Server.Shutdown leaves an upgraded connection open. The entrance
// must end it through the context of the server.
func TestEntranceServerEndsRequestsAtShutdown(t *testing.T) {
	cfg, err := parseConfig(listenerArgs(t, writeSecret(t, testSecret, 0o600)), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	started, ended := make(chan struct{}), make(chan struct{})
	server, err := newEntranceServer(cfg, venueAuthority{}, nilSessions{}, logger)
	if err != nil {
		t.Fatalf("newEntranceServer: %v", err)
	}
	server.server.Handler = http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		close(started)
		<-r.Context().Done()
		close(ended)
	})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- server.run(ctx) }()
	go func() {
		response, err := http.Get("http://" + server.addr())
		if err == nil {
			_ = response.Body.Close()
		}
	}()
	<-started
	cancel()
	select {
	case <-ended:
	case <-time.After(listenerShutdownTimeout / 2):
		t.Fatal("the request outlived the shutdown")
	}
	if err := <-done; err != nil {
		t.Fatalf("run: %v", err)
	}
}

// The limits on a normal request must not end a connection that stays open
// for the whole event.
func TestEntranceConnectionOutlivesRequestTimeouts(t *testing.T) {
	const requestTimeout = 100 * time.Millisecond
	liveKit := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		conn, _, err := http.NewResponseController(w).Hijack()
		if err != nil {
			t.Errorf("hijack: %v", err)
			return
		}
		defer conn.Close()
		_, _ = io.WriteString(conn, "HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n")
		_, _ = io.Copy(conn, conn)
	}))
	defer liveKit.Close()
	cfg, err := parseConfig(append(listenerArgs(t, writeSecret(t, testSecret, 0o600)), "-livekit-url", liveKit.URL), io.Discard)
	if err != nil {
		t.Fatalf("parseConfig: %v", err)
	}
	server, err := newEntranceServer(cfg, venueAuthority{}, nilSessions{}, slog.New(slog.NewTextHandler(io.Discard, nil)))
	if err != nil {
		t.Fatalf("newEntranceServer: %v", err)
	}
	server.server.ReadTimeout, server.server.WriteTimeout = requestTimeout, requestTimeout
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- server.run(ctx) }()
	defer func() {
		cancel()
		if err := <-done; err != nil {
			t.Errorf("run: %v", err)
		}
	}()
	request, err := http.NewRequest(http.MethodGet, "http://"+server.addr()+"/rtc", nil)
	if err != nil {
		t.Fatalf("request: %v", err)
	}
	request.Header = http.Header{"Authorization": {"Bearer token"}, "Connection": {"Upgrade"}, "Upgrade": {"websocket"}}
	response, err := http.DefaultTransport.RoundTrip(request)
	if err != nil {
		t.Fatalf("join: %v", err)
	}
	stream, ok := response.Body.(io.ReadWriteCloser)
	if !ok {
		t.Fatalf("got status %d without a stream", response.StatusCode)
	}
	defer stream.Close()

	time.Sleep(3 * requestTimeout)
	if _, err := io.WriteString(stream, "ping"); err != nil {
		t.Fatalf("write: %v", err)
	}
	answer := make([]byte, len("ping"))
	if _, err := io.ReadFull(stream, answer); err != nil || string(answer) != "ping" {
		t.Fatalf("got %q, %v, want the echo", answer, err)
	}
}

type nilSessions struct{}

func (nilSessions) OpenSession(string, func()) (func(), error) { return func() {}, nil }
