package ntp

import (
	"context"
	"encoding/binary"
	"errors"
	"net"
	"sync/atomic"
	"testing"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// Test-only limits. They are not approved production values.
const (
	testTimeout        = 2 * time.Second
	testShortTimeout   = 200 * time.Millisecond
	testMaxUncertainty = 500 * time.Millisecond
	testDriftPPM       = 100
)

// Header offsets of the NTP packet (RFC 5905 section 7.3), written out
// here so that the tests do not trust the constants of the client.
const (
	offStratum   = 1
	offPrecision = 3
	offRootDelay = 4
	offRootDisp  = 8
	offRefID     = 12
	offOrigin    = 24
	offReceive   = 32
	offTransmit  = 40
	packetLen    = 48
)

// world supplies the true venue UTC and the monotonic clock of a test.
type world struct {
	start time.Time
	utc   time.Time
}

func newWorld() *world {
	return &world{start: time.Now(), utc: time.Date(2026, 12, 29, 15, 0, 0, 123_456_789, time.UTC)}
}

func (w *world) monotonic() time.Duration { return time.Since(w.start) }

func (w *world) truth(at time.Duration) time.Time { return w.utc.Add(at) }

// stamp encodes an instant as NTP Q32.32 seconds.
func stamp(t time.Time) uint64 {
	const unixToNTP = 2208988800
	return uint64(t.Unix()+unixToNTP)<<32 | uint64(t.Nanosecond())<<32/1_000_000_000
}

// goodAnswer builds a valid stratum 1 answer for request.
func (w *world) goodAnswer(request []byte, shift time.Duration) []byte {
	answer := make([]byte, packetLen)
	answer[0] = 0<<6 | 4<<3 | 4
	answer[offStratum] = 1
	answer[offPrecision] = 0xEC                                  // 2^-20 s
	binary.BigEndian.PutUint32(answer[offRootDelay:], 1<<16/500) // 2 ms
	binary.BigEndian.PutUint32(answer[offRootDisp:], 1<<16/1000) // 1 ms
	copy(answer[offOrigin:offOrigin+8], request[offTransmit:offTransmit+8])
	binary.BigEndian.PutUint64(answer[offReceive:], stamp(w.truth(w.monotonic()).Add(shift)))
	binary.BigEndian.PutUint64(answer[offTransmit:], stamp(w.truth(w.monotonic()).Add(shift)))
	return answer
}

// responder returns the datagrams that answer one request.
type responder func(request []byte) [][]byte

// startServer runs a real UDP server on loopback.
func startServer(t *testing.T, respond responder) string {
	t.Helper()
	conn, err := net.ListenUDP("udp", &net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatalf("ListenUDP() error = %v", err)
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		buf := make([]byte, 1024)
		for {
			n, from, err := conn.ReadFromUDP(buf)
			if err != nil {
				return
			}
			for _, datagram := range respond(append([]byte(nil), buf[:n]...)) {
				if _, err := conn.WriteToUDP(datagram, from); err != nil {
					return
				}
			}
		}
	}()
	t.Cleanup(func() {
		_ = conn.Close()
		<-done
	})
	return conn.LocalAddr().String()
}

func (w *world) honest(shift time.Duration) responder {
	return func(request []byte) [][]byte { return [][]byte{w.goodAnswer(request, shift)} }
}

func (w *world) config(minAgreeing int, servers ...string) Config {
	return Config{
		Servers:        servers,
		MinAgreeing:    minAgreeing,
		Timeout:        testTimeout,
		MaxUncertainty: testMaxUncertainty,
		MaxDriftPPM:    testDriftPPM,
		Monotonic:      w.monotonic,
	}
}

func poll(t *testing.T, cfg Config) (Round, error) {
	t.Helper()
	client, err := NewClient(cfg)
	if err != nil {
		t.Fatalf("NewClient() error = %v", err)
	}
	round, err := client.Poll(context.Background())
	if len(round.Results) != len(cfg.Servers) {
		t.Fatalf("Poll() returned %d results for %d servers", len(round.Results), len(cfg.Servers))
	}
	return round, err
}

// wantTruth checks that the reference bounds the true venue UTC.
func wantTruth(t *testing.T, w *world, ref venuetime.Reference) {
	t.Helper()
	if ref.Source != venuetime.SourceNTP || ref.UTC.Location() != time.UTC {
		t.Fatalf("reference %+v, want an NTP reference in UTC", ref)
	}
	if ref.Monotonic <= 0 || ref.Monotonic > w.monotonic() {
		t.Fatalf("reference monotonic %v lies outside the test run", ref.Monotonic)
	}
	if gap := ref.UTC.Sub(w.truth(ref.Monotonic)).Abs(); gap > ref.Uncertainty {
		t.Fatalf("reference is %v from the truth, beyond its uncertainty %v", gap, ref.Uncertainty)
	}
}

func TestPollMeasuresVenueTime(t *testing.T) {
	w := newWorld()
	round, err := poll(t, w.config(1, startServer(t, w.honest(0))))
	if err != nil {
		t.Fatalf("Poll() error = %v", err)
	}
	wantTruth(t, w, round.Reference)
	if round.Agreeing != 1 {
		t.Fatalf("Agreeing = %d, want 1", round.Agreeing)
	}
	// Half the root delay plus the root dispersion is the floor.
	if floor := 1900 * time.Microsecond; round.Reference.Uncertainty < floor {
		t.Fatalf("uncertainty %v omits the 2 ms root distance of the server", round.Reference.Uncertainty)
	}

	service, err := venuetime.NewService(venuetime.ServiceConfig{
		Monotonic: w.monotonic, FreshLimit: time.Minute, HoldoverLimit: time.Hour,
		MaxDriftPPM: testDriftPPM, StepThreshold: time.Second,
	})
	if err != nil {
		t.Fatalf("NewService() error = %v", err)
	}
	if _, err := service.Update(round.Reference); err != nil {
		t.Fatalf("the estimator refused the reference: %v", err)
	}
	if got := service.Now().State; got != venuetime.StateSynchronized {
		t.Fatalf("estimator state %v after the reference, want synchronized", got)
	}
}

func TestPollChargesNetworkDelayToUncertainty(t *testing.T) {
	const delay = 60 * time.Millisecond
	w := newWorld()
	// All delay sits on the way back, the worst case for the midpoint.
	server := startServer(t, func(request []byte) [][]byte {
		answer := w.goodAnswer(request, 0)
		time.Sleep(delay)
		return [][]byte{answer}
	})
	round, err := poll(t, w.config(1, server))
	if err != nil {
		t.Fatalf("Poll() error = %v", err)
	}
	wantTruth(t, w, round.Reference)
	if round.Reference.Uncertainty < delay/2 {
		t.Fatalf("uncertainty %v, want at least half of the %v round trip", round.Reference.Uncertainty, delay)
	}
}

func TestPollSubtractsServerProcessingTime(t *testing.T) {
	const processing = 100 * time.Millisecond
	w := newWorld()
	server := startServer(t, func(request []byte) [][]byte {
		received := stamp(w.truth(w.monotonic()))
		time.Sleep(processing)
		answer := w.goodAnswer(request, 0)
		binary.BigEndian.PutUint64(answer[offReceive:], received)
		return [][]byte{answer}
	})
	round, err := poll(t, w.config(1, server))
	if err != nil {
		t.Fatalf("Poll() error = %v", err)
	}
	wantTruth(t, w, round.Reference)
	if round.Reference.Uncertainty >= processing/2 {
		t.Fatalf("uncertainty %v charges the server processing time", round.Reference.Uncertainty)
	}
}

func TestRequestRevealsNoClientState(t *testing.T) {
	w := newWorld()
	requests := make(chan []byte, 2)
	server := startServer(t, func(request []byte) [][]byte {
		requests <- request
		return [][]byte{w.goodAnswer(request, 0)}
	})
	for range 2 {
		if _, err := poll(t, w.config(1, server)); err != nil {
			t.Fatalf("Poll() error = %v", err)
		}
	}
	if len(requests) != 2 {
		t.Fatalf("server received %d requests, want 2", len(requests))
	}
	first, second := <-requests, <-requests
	for _, request := range [][]byte{first, second} {
		if len(request) != packetLen || request[0] != 4<<3|3 {
			t.Fatalf("request % x, want a 48-byte version 4 client packet", request)
		}
		for i, b := range request[1:offTransmit] {
			if b != 0 {
				t.Fatalf("request byte %d is %#x, want zero", i+1, b)
			}
		}
	}
	if string(first[offTransmit:]) == string(second[offTransmit:]) {
		t.Fatal("two requests carry the same cookie")
	}
}

func TestPollRefusesBadAnswers(t *testing.T) {
	put64 := func(offset int, value uint64) func([]byte) []byte {
		return func(a []byte) []byte { binary.BigEndian.PutUint64(a[offset:], value); return a }
	}
	setByte := func(offset int, value byte) func([]byte) []byte {
		return func(a []byte) []byte { a[offset] = value; return a }
	}
	year := func(y int) uint64 { return stamp(time.Date(y, 1, 1, 0, 0, 0, 0, time.UTC)) }
	both := func(value uint64) func([]byte) []byte {
		return func(a []byte) []byte { return put64(offReceive, value)(put64(offTransmit, value)(a)) }
	}
	cases := map[string]func([]byte) []byte{
		"unsynchronized server":        setByte(0, 3<<6|4<<3|4),
		"client mode":                  setByte(0, 4<<3|3),
		"broadcast mode":               setByte(0, 4<<3|5),
		"version 2":                    setByte(0, 2<<3|4),
		"stratum 16":                   setByte(offStratum, 16),
		"precision above one second":   setByte(offPrecision, 1),
		"zero receive time":            put64(offReceive, 0),
		"zero transmit time":           put64(offTransmit, 0),
		"transmit before receive":      put64(offTransmit, stamp(newWorld().utc.Add(-time.Hour))),
		"processing beyond round trip": put64(offReceive, stamp(newWorld().utc.Add(-time.Hour))),
		"clock at the Unix epoch":      both(year(1970)),
		"clock before the first build": both(year(2020)),
		"root distance too large": func(a []byte) []byte {
			binary.BigEndian.PutUint32(a[offRootDisp:], 2<<16)
			return a
		},
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			w := newWorld()
			server := startServer(t, func(request []byte) [][]byte {
				return [][]byte{mutate(w.goodAnswer(request, 0))}
			})
			round, err := poll(t, w.config(1, server))
			if !errors.Is(err, ErrNoAgreement) {
				t.Fatalf("Poll() error = %v, want %v", err, ErrNoAgreement)
			}
			if !errors.Is(round.Results[0].Err, ErrBadAnswer) {
				t.Fatalf("server error = %v, want %v", round.Results[0].Err, ErrBadAnswer)
			}
			if round.Reference != (venuetime.Reference{}) {
				t.Fatalf("Poll() returned reference %+v with an error", round.Reference)
			}
		})
	}
}

// A sender that does not see the request cannot know the cookie. Its
// datagrams must neither count as an answer nor end the wait for one.
func TestPollIgnoresForgedDatagrams(t *testing.T) {
	w := newWorld()
	server := startServer(t, func(request []byte) [][]byte {
		forged := w.goodAnswer(request, time.Hour)
		forged[offOrigin] ^= 0xFF
		kiss := w.goodAnswer(request, 0)
		kiss[offOrigin] ^= 0xFF
		kiss[offStratum] = 0
		copy(kiss[offRefID:], "DENY")
		return [][]byte{forged, kiss, {1, 2, 3}, {}, w.goodAnswer(request, 0)}
	})
	round, err := poll(t, w.config(1, server))
	if err != nil {
		t.Fatalf("Poll() error = %v; server error = %v", err, round.Results[0].Err)
	}
	wantTruth(t, w, round.Reference)
}

func TestPollReportsKissOfDeath(t *testing.T) {
	for _, tc := range []struct{ id, want string }{{"RATE", "RATE"}, {"DENY", "DENY"}, {"A\nB\x00", "unknown"}} {
		w := newWorld()
		server := startServer(t, func(request []byte) [][]byte {
			answer := w.goodAnswer(request, 0)
			answer[0] = 3<<6 | 4<<3 | 4
			answer[offStratum] = 0
			copy(answer[offRefID:offRefID+4], tc.id)
			return [][]byte{answer}
		})
		round, err := poll(t, w.config(1, server))
		if !errors.Is(err, ErrNoAgreement) {
			t.Fatalf("Poll() error = %v, want %v", err, ErrNoAgreement)
		}
		var kiss *KissError
		if !errors.As(round.Results[0].Err, &kiss) || kiss.Code != tc.want {
			t.Fatalf("server error = %v, want kiss code %q", round.Results[0].Err, tc.want)
		}
	}
}

func TestPollSurvivesSilentServer(t *testing.T) {
	w := newWorld()
	silent := startServer(t, func([]byte) [][]byte { return nil })
	cfg := w.config(2, startServer(t, w.honest(0)), silent, startServer(t, w.honest(0)))
	cfg.Timeout = testShortTimeout
	started := time.Now()
	round, err := poll(t, cfg)
	if err != nil {
		t.Fatalf("Poll() error = %v", err)
	}
	if elapsed := time.Since(started); elapsed > testTimeout {
		t.Fatalf("Poll() took %v with a %v timeout", elapsed, testShortTimeout)
	}
	if round.Agreeing != 2 || round.Results[1].Err == nil {
		t.Fatalf("Agreeing = %d, silent server error = %v; want 2 and an error", round.Agreeing, round.Results[1].Err)
	}
	wantTruth(t, w, round.Reference)
}

func TestPollOutvotesOneWrongServer(t *testing.T) {
	w := newWorld()
	cfg := w.config(2, startServer(t, w.honest(time.Hour)), startServer(t, w.honest(0)), startServer(t, w.honest(0)))
	round, err := poll(t, cfg)
	if err != nil {
		t.Fatalf("Poll() error = %v", err)
	}
	if round.Agreeing != 2 {
		t.Fatalf("Agreeing = %d, want the 2 honest servers", round.Agreeing)
	}
	wantTruth(t, w, round.Reference)
}

func TestPollRefusesDisagreement(t *testing.T) {
	w := newWorld()
	for name, minAgreeing := range map[string]int{"minimum of two": 2, "minimum of one": 1} {
		t.Run(name, func(t *testing.T) {
			cfg := w.config(minAgreeing, startServer(t, w.honest(time.Hour)), startServer(t, w.honest(0)))
			if round, err := poll(t, cfg); !errors.Is(err, ErrNoAgreement) {
				t.Fatalf("Poll() = %+v, %v; want %v", round.Reference, err, ErrNoAgreement)
			}
		})
	}
}

// Two names of one server must not count as two agreeing servers.
func TestPollCountsOneServerOnce(t *testing.T) {
	w := newWorld()
	addr := startServer(t, w.honest(0))
	_, port, err := net.SplitHostPort(addr)
	if err != nil {
		t.Fatal(err)
	}
	round, err := poll(t, w.config(2, addr, net.JoinHostPort("::ffff:127.0.0.1", port)))
	if !errors.Is(err, ErrNoAgreement) || !errors.Is(round.Results[1].Err, ErrDuplicate) {
		t.Fatalf("Poll() error = %v, second result = %v; want %v and %v",
			err, round.Results[1].Err, ErrNoAgreement, ErrDuplicate)
	}
}

func TestPollStopsWithContext(t *testing.T) {
	w := newWorld()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var asked atomic.Bool
	server := startServer(t, func([]byte) [][]byte {
		asked.Store(true)
		cancel()
		return nil
	})
	cfg := w.config(1, server)
	cfg.Timeout = time.Minute
	client, err := NewClient(cfg)
	if err != nil {
		t.Fatalf("NewClient() error = %v", err)
	}
	started := time.Now()
	if _, err := client.Poll(ctx); !errors.Is(err, context.Canceled) {
		t.Fatalf("Poll() error = %v, want %v", err, context.Canceled)
	}
	if !asked.Load() || time.Since(started) > testTimeout {
		t.Fatalf("Poll() asked = %v and took %v", asked.Load(), time.Since(started))
	}
}

func TestNewClientRejectsInvalidConfig(t *testing.T) {
	cases := map[string]func(*Config){
		"no servers":              func(c *Config) { c.Servers = nil },
		"server without port":     func(c *Config) { c.Servers = []string{"ntp.venue.test"} },
		"server without host":     func(c *Config) { c.Servers = []string{":123"} },
		"repeated server":         func(c *Config) { c.Servers = []string{"a.test:123", "a.test:123"} },
		"zero minimum":            func(c *Config) { c.MinAgreeing = 0 },
		"minimum above servers":   func(c *Config) { c.MinAgreeing = 2 },
		"zero timeout":            func(c *Config) { c.Timeout = 0 },
		"zero uncertainty limit":  func(c *Config) { c.MaxUncertainty = 0 },
		"drift above one million": func(c *Config) { c.MaxDriftPPM = 1_000_001 },
		"no monotonic clock":      func(c *Config) { c.Monotonic = nil },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			cfg := newWorld().config(1, "ntp.venue.test:123")
			mutate(&cfg)
			if _, err := NewClient(cfg); !errors.Is(err, ErrInvalidConfig) {
				t.Fatalf("NewClient() error = %v, want %v", err, ErrInvalidConfig)
			}
		})
	}
}
