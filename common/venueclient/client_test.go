package venueclient

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

// Test-only limits. They are not approved production values.
const (
	testMaxRoundTrip = 100 * time.Millisecond
	testMaxAge       = 5 * time.Second
	testDriftPPM     = 100
	testWait         = 5 * time.Second
)

var testUTC = time.Date(2026, 12, 29, 10, 0, 0, 0, time.UTC)

// daemon is a TLS server with a clock that only the test moves. Each
// request takes roundTrip on that clock.
type daemon struct {
	server *httptest.Server

	mu        sync.Mutex
	now       time.Duration
	roundTrip time.Duration
	status    int
	body      string
	requests  int
}

func (d *daemon) monotonic() time.Duration { d.mu.Lock(); defer d.mu.Unlock(); return d.now }

func (d *daemon) advance(by time.Duration) { d.mu.Lock(); defer d.mu.Unlock(); d.now += by }

func (d *daemon) answer(status int, body string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	d.status, d.body = status, body
}

func (d *daemon) synced(state string, utc time.Time, uncertainty time.Duration, epoch int) {
	d.answer(http.StatusOK, fmt.Sprintf(`{"state":%q,"utc":%q,"uncertainty_ns":%d,"source":"ntp","epoch":%d,"later":1}`,
		state, utc.Format("2006-01-02T15:04:05.000000000Z"), uncertainty.Nanoseconds(), epoch))
}

func startDaemon(t *testing.T) *daemon {
	t.Helper()
	d := &daemon{now: time.Hour, roundTrip: 20 * time.Millisecond}
	d.server = httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		d.mu.Lock()
		defer d.mu.Unlock()
		d.requests++
		d.now += d.roundTrip
		if r.URL.Path == "/elsewhere" {
			// A client that follows a redirect finds a usable answer.
			fmt.Fprint(w, `{"state":"synchronized","utc":"2026-12-29T10:00:00.000000000Z","uncertainty_ns":1,"source":"ntp","epoch":1}`)
			return
		}
		if r.Method != http.MethodGet || r.URL.RequestURI() != "/v0/time" || r.ContentLength != 0 {
			d.status = http.StatusBadRequest
		}
		w.Header().Set("Location", "/elsewhere")
		w.WriteHeader(d.status)
		_, _ = w.Write([]byte(d.body))
	}))
	t.Cleanup(d.server.Close)
	return d
}

func (d *daemon) config() Config {
	roots := x509.NewCertPool()
	roots.AddCert(d.server.Certificate())
	return Config{
		Addr: d.server.Listener.Addr().String(), TLS: &tls.Config{RootCAs: roots},
		Monotonic: d.monotonic, Interval: 10 * time.Millisecond, Timeout: testWait,
		MaxRoundTrip: testMaxRoundTrip, MaxAge: testMaxAge, MaxDriftPPM: testDriftPPM,
		Logger: slog.New(slog.DiscardHandler),
	}
}

func newClient(t *testing.T, cfg Config) *Client {
	t.Helper()
	client, err := New(cfg)
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	return client
}

func refresh(t *testing.T, client *Client) {
	t.Helper()
	if err := client.Refresh(context.Background()); err != nil {
		t.Fatalf("Refresh() error = %v", err)
	}
}

func TestAnswerSitsAtMidpointAndAges(t *testing.T) {
	d := startDaemon(t)
	d.synced("synchronized", testUTC, 2*time.Millisecond, 3)
	client := newClient(t, d.config())
	if got := client.Now(); got != (Estimate{}) {
		t.Fatalf("estimate before the first answer %+v, want unsynchronized", got)
	}
	refresh(t, client)
	// The answer is 10 ms old: half of the 20 ms round trip. Drift adds
	// 1 us to the 2 ms of the daemon and the 10 ms of the round trip.
	want := Estimate{UTC: testUTC.Add(10 * time.Millisecond), Uncertainty: 12*time.Millisecond + time.Microsecond,
		State: StateSynchronized, Epoch: 3, Timeline: 1}
	if got := client.Now(); got != want {
		t.Fatalf("Now() = %+v, want %+v", got, want)
	}
	d.advance(testMaxAge - 10*time.Millisecond)
	want.UTC, want.Uncertainty = testUTC.Add(testMaxAge), 12*time.Millisecond+500*time.Microsecond
	if got := client.Now(); got != want {
		t.Fatalf("Now() at the maximum age = %+v, want %+v", got, want)
	}
	d.advance(1)
	if got := client.Now(); got.State != StateUnsynchronized || !got.UTC.IsZero() {
		t.Fatalf("Now() beyond the maximum age = %+v, want unsynchronized", got)
	}
}

func TestStatesPassThrough(t *testing.T) {
	d := startDaemon(t)
	client := newClient(t, d.config())
	d.synced("holdover", testUTC, time.Millisecond, 3)
	refresh(t, client)
	if got := client.Now(); got.State != StateHoldover {
		t.Fatalf("state %v, want holdover", got.State)
	}
	// An unsynchronized answer replaces a usable one at once.
	d.answer(http.StatusOK, `{"state":"unsynchronized","source":"ntp","epoch":3}`)
	refresh(t, client)
	if got := client.Now(); got.State != StateUnsynchronized || !got.UTC.IsZero() {
		t.Fatalf("Now() = %+v, want unsynchronized", got)
	}
}

func TestBadAnswersCountAsFailures(t *testing.T) {
	good := `"utc":"2026-12-29T10:00:00.000000000Z","uncertainty_ns":1`
	cases := map[string]struct {
		status int
		body   string
	}{
		"error status":         {500, `{"error":{"code":"internal","message":"x"}}`},
		"redirect":             {302, ``},
		"not JSON":             {200, `time`},
		"trailing data":        {200, `{"state":"synchronized",` + good + `,"source":"ntp","epoch":1}{}`},
		"unknown state":        {200, `{"state":"fine",` + good + `,"source":"ntp","epoch":1}`},
		"no instant":           {200, `{"state":"synchronized","uncertainty_ns":1,"source":"ntp","epoch":1}`},
		"no uncertainty":       {200, `{"state":"synchronized","utc":"2026-12-29T10:00:00.000000000Z","source":"ntp","epoch":1}`},
		"negative uncertainty": {200, `{"state":"synchronized","utc":"2026-12-29T10:00:00.000000000Z","uncertainty_ns":-1,"source":"ntp","epoch":1}`},
		"huge uncertainty":     {200, `{"state":"synchronized","utc":"2026-12-29T10:00:00.000000000Z","uncertainty_ns":9223372036854775807,"source":"ntp","epoch":1}`},
		"other zone":           {200, `{"state":"synchronized","utc":"2026-12-29T10:00:00.000000000+00:00","uncertainty_ns":1,"source":"ntp","epoch":1}`},
		"epoch zero":           {200, `{"state":"synchronized",` + good + `,"source":"ntp","epoch":0}`},
		"oversized":            {200, `{"state":"synchronized",` + good + `,"source":"ntp","epoch":1,"x":"` + strings.Repeat("a", 8192) + `"}`},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			d := startDaemon(t)
			client := newClient(t, d.config())
			d.synced("synchronized", testUTC, time.Millisecond, 1)
			refresh(t, client)
			d.answer(tc.status, tc.body)
			if err := client.Refresh(context.Background()); err == nil {
				t.Fatal("Refresh() accepted the answer")
			}
			// The earlier answer stays usable until it is too old.
			if got := client.Now(); got.State != StateSynchronized {
				t.Fatalf("Now() = %+v after one failure, want the earlier answer", got)
			}
			d.advance(testMaxAge)
			if got := client.Now(); got.State != StateUnsynchronized {
				t.Fatalf("Now() = %+v, want unsynchronized", got)
			}
		})
	}
}

func TestSlowAnswerIsDiscarded(t *testing.T) {
	d := startDaemon(t)
	d.synced("synchronized", testUTC, time.Millisecond, 1)
	client := newClient(t, d.config())
	d.roundTrip = testMaxRoundTrip
	refresh(t, client)
	d.roundTrip = testMaxRoundTrip + 1
	if err := client.Refresh(context.Background()); err == nil {
		t.Fatal("Refresh() accepted an answer beyond the maximum round trip")
	}
}

// follow makes the daemon answer with true time shifted by shift.
func (d *daemon) follow(shift time.Duration, epoch int) {
	d.synced("synchronized", testUTC.Add(d.monotonic()-time.Hour+shift), time.Millisecond, epoch)
}

func TestTimelineFollowsContract(t *testing.T) {
	const jump = 300 * time.Millisecond
	reconnect := func(d *daemon) { d.server.CloseClientConnections() }
	cases := map[string]struct {
		between func(t *testing.T, d *daemon, client *Client)
		shift   time.Duration
		epoch   int
		want    uint64
	}{
		"same connection":                    {nil, 0, 1, 1},
		"jump within one epoch":              {nil, jump, 1, 1},
		"new epoch":                          {nil, 0, 2, 2},
		"new connection":                     {func(_ *testing.T, d *daemon, _ *Client) { reconnect(d) }, 0, 1, 1},
		"new connection with repeated epoch": {func(_ *testing.T, d *daemon, _ *Client) { reconnect(d) }, jump, 1, 2},
		"new connection after a long gap": {func(_ *testing.T, d *daemon, _ *Client) {
			reconnect(d)
			d.advance(10 * testMaxAge)
		}, 0, 1, 1},
		"unsynchronized answer, then same time": {func(t *testing.T, d *daemon, c *Client) {
			d.answer(http.StatusOK, `{"state":"unsynchronized","source":"ntp","epoch":1}`)
			refresh(t, c)
		}, 0, 1, 1},
		"unsynchronized answer, then other time": {func(t *testing.T, d *daemon, c *Client) {
			d.answer(http.StatusOK, `{"state":"unsynchronized","source":"ntp","epoch":1}`)
			refresh(t, c)
		}, jump, 1, 2},
		// The slow answer arrives on the new connection and is thrown
		// away. The next one still needs the check.
		"new connection seen by a discarded answer": {func(t *testing.T, d *daemon, c *Client) {
			reconnect(d)
			d.roundTrip *= 100
			if err := c.Refresh(context.Background()); err == nil {
				t.Fatal("Refresh() accepted a slow answer")
			}
			d.roundTrip /= 100
		}, jump, 1, 2},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			d := startDaemon(t)
			client := newClient(t, d.config())
			d.follow(0, 1)
			refresh(t, client)
			if tc.between != nil {
				tc.between(t, d, client)
			}
			d.follow(tc.shift, tc.epoch)
			refresh(t, client)
			if got := client.Now(); got.State != StateSynchronized || got.Timeline != tc.want {
				t.Fatalf("Now() = %+v, want timeline %d", got, tc.want)
			}
		})
	}
}

func TestRunKeepsTimeAndLogsChanges(t *testing.T) {
	d := startDaemon(t)
	d.roundTrip = 0
	d.synced("synchronized", testUTC, time.Millisecond, 1)
	var logs bytes.Buffer
	cfg := d.config()
	cfg.Logger = slog.New(slog.NewTextHandler(&logs, nil))
	client := newClient(t, cfg)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { defer close(done); client.Run(ctx) }()
	wait := func(requests int) {
		t.Helper()
		d.mu.Lock()
		target := d.requests + requests
		d.mu.Unlock()
		for deadline := time.Now().Add(testWait); time.Now().Before(deadline); time.Sleep(time.Millisecond) {
			d.mu.Lock()
			reached := d.requests >= target
			d.mu.Unlock()
			if reached {
				return
			}
		}
		t.Fatal("Run() stopped asking")
	}
	wait(5)
	d.answer(http.StatusInternalServerError, "")
	wait(5)
	d.synced("synchronized", testUTC, time.Millisecond, 1)
	wait(5)
	cancel()
	select {
	case <-done:
	case <-time.After(testWait):
		t.Fatal("Run() did not stop")
	}
	text := logs.String()
	if got := strings.Count(text, "venue time request failed"); got != 1 {
		t.Fatalf("%d failure lines for one outage, want 1:\n%s", got, text)
	}
	if got := strings.Count(text, "venue time received"); got != 2 {
		t.Fatalf("%d success lines, want one at start and one after the outage:\n%s", got, text)
	}
}

func TestNewRejectsInvalidConfig(t *testing.T) {
	cases := map[string]func(*Config){
		"no address":           func(c *Config) { c.Addr = "" },
		"address without port": func(c *Config) { c.Addr = "time.venue.test" },
		"address without host": func(c *Config) { c.Addr = ":443" },
		"address with path":    func(c *Config) { c.Addr = "time.venue.test:443/x" },
		"no TLS":               func(c *Config) { c.TLS = nil },
		"verification off":     func(c *Config) { c.TLS = &tls.Config{InsecureSkipVerify: true} },
		"no clock":             func(c *Config) { c.Monotonic = nil },
		"no logger":            func(c *Config) { c.Logger = nil },
		"zero interval":        func(c *Config) { c.Interval = 0 },
		"zero timeout":         func(c *Config) { c.Timeout = 0 },
		"zero round trip":      func(c *Config) { c.MaxRoundTrip = 0 },
		"age below interval":   func(c *Config) { c.MaxAge = c.Interval },
		"drift too large":      func(c *Config) { c.MaxDriftPPM = 1_000_001 },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			cfg := startDaemon(t).config()
			mutate(&cfg)
			if _, err := New(cfg); !errors.Is(err, ErrInvalidConfig) {
				t.Fatalf("New() error = %v, want %v", err, ErrInvalidConfig)
			}
		})
	}
}

// A packet may arrive before the latest answer and be mapped after it.
func TestAtCarriesBothWays(t *testing.T) {
	d := startDaemon(t)
	d.roundTrip = 0
	d.synced("synchronized", testUTC, 2*time.Millisecond, 3)
	client := newClient(t, d.config())
	refresh(t, client)
	for _, age := range []time.Duration{-time.Second, 0, time.Second} {
		want := Estimate{UTC: testUTC.Add(age), Uncertainty: 2*time.Millisecond + age.Abs()/10_000,
			State: StateSynchronized, Epoch: 3, Timeline: 1}
		if got := client.At(d.monotonic() + age); got != want {
			t.Fatalf("At(%v) = %+v, want %+v", age, got, want)
		}
	}
}
