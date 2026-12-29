package capturemap

import (
	"errors"
	"math/rand/v2"
	"testing"
	"time"

	"github.com/abuzucom/elysium/gateway/internal/rtptime"
)

const (
	frame    = 10 * time.Millisecond
	samples  = 480
	venueUnc = 5 * time.Millisecond
)

func testConfig() Config {
	return Config{
		SampleRateHz: 48000, ReorderWindow: 100 * time.Millisecond, MaxForwardJump: time.Second,
		JumpLimit: 20 * time.Millisecond, DelayBound: 20 * time.Millisecond, Window: 10 * time.Second,
		Holdover: 60 * time.Second, MaxUncertainty: 100 * time.Millisecond, SourceDriftPPM: 100,
	}
}

// world is a simulated venue and one source. Venue UTC is exact.
type world struct {
	t      *testing.T
	mapper *Mapper
	utc    time.Time
	venue  Venue

	// now is the arrival clock of the gateway at the next capture.
	now time.Duration
	// skew and ppm describe the source clock.
	skew  time.Duration
	ppm   int64
	delay time.Duration
	rtp   uint32
	ssrc  uint32
}

func newWorld(t *testing.T) *world {
	t.Helper()
	mapper, err := New(testConfig())
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	w := &world{t: t, mapper: mapper, utc: time.Date(2026, 12, 29, 20, 0, 0, 0, time.UTC),
		now: time.Hour, skew: -7 * time.Hour, delay: 10 * time.Millisecond, rtp: 1000, ssrc: 1}
	w.venue = Venue{Valid: true, UTC: w.utc, Uncertainty: venueUnc, Epoch: 3, Timeline: 1}
	mapper.StartSource()
	return w
}

func (w *world) captureClock() uint64 {
	drift := time.Duration(int64(w.now) / 1_000_000 * w.ppm)
	return rtptime.EncodeNTPTime(w.utc.Add(w.now + w.skew + drift))
}

// send captures one frame now and advances the world by one frame.
func (w *world) send() Result {
	w.t.Helper()
	result := w.mapper.Observe(Packet{Arrival: w.now + w.delay, SSRC: w.ssrc, RTP: w.rtp, Capture: w.captureClock(), HasCapture: true}, w.venue)
	if result.HasOffset != (result.Status.State != StateUnmapped) || (result.Status.Reason == "") == (result.Status.State == StateUnmapped) {
		w.t.Fatalf("offset, state, and reason disagree: %+v", result)
	}
	if result.HasOffset {
		mapped := w.captureClock() + uint64(result.Offset)
		gap := time.Duration(int64(mapped-rtptime.EncodeNTPTime(w.utc.Add(w.now))) >> 2 * 1_000_000_000 >> 30)
		if gap.Abs() > result.Status.Uncertainty {
			w.t.Fatalf("mapped time is %v from the truth, beyond %v", gap, result.Status.Uncertainty)
		}
	}
	w.now += frame
	w.rtp += samples
	return result
}

func (w *world) sendFor(d time.Duration) Result {
	w.t.Helper()
	var last Result
	for end := w.now + d; w.now < end; {
		last = w.send()
	}
	return last
}

func want(t *testing.T, got Status, state State, reason Reason, stream, timeline uint64) {
	t.Helper()
	if got.State != state || got.Reason != reason || got.StreamEpoch != stream || got.Timeline != timeline {
		t.Fatalf("status %+v, want %s %q in stream epoch %d and timeline %d", got, state, reason, stream, timeline)
	}
}

// send checks every mapped packet against the truth, so this covers the
// uncertainty under jitter and drift in both directions.
func TestMappingBoundsTruth(t *testing.T) {
	for _, ppm := range []int64{-100, 0, 100} {
		w := newWorld(t)
		w.ppm = ppm
		random := rand.New(rand.NewPCG(1, 2))
		for range 3000 {
			w.delay = time.Duration(random.Int64N(int64(20 * time.Millisecond)))
			got := w.send()
			want(t, got.Status, StateMapped, "", 1, 1)
			if limit := 17 * time.Millisecond; got.Status.Uncertainty > limit {
				t.Fatalf("uncertainty %v, want at most %v", got.Status.Uncertainty, limit)
			}
			if got.Status.VenueEpoch != 3 {
				t.Fatalf("venue epoch %d, want 3", got.Status.VenueEpoch)
			}
		}
	}
}

func TestSlowPacketsDoNotMoveTheMapping(t *testing.T) {
	w := newWorld(t)
	w.delay = 0
	before := w.send().Offset
	// Network congestion delays packets far beyond the bound.
	w.delay = 300 * time.Millisecond
	got := w.sendFor(5 * time.Second)
	want(t, got.Status, StateMapped, "", 1, 1)
	if got.Offset != before {
		t.Fatalf("offset moved by %d under congestion", got.Offset-before)
	}
}

func TestCaptureRange(t *testing.T) {
	w := newWorld(t)
	first := w.captureClock()
	w.sendFor(time.Second)
	last := w.captureClock()
	got := w.send().Status
	if !got.HasCapture || got.FromCapture != first || got.SeenCapture != last {
		t.Fatalf("range %x to %x, want %x to %x", got.FromCapture, got.SeenCapture, first, last)
	}
	// A late packet does not move the range back.
	w.now -= 3 * frame
	w.rtp -= 3 * samples
	if got := w.send().Status; got.SeenCapture != last || got.FromCapture != first {
		t.Fatalf("a late packet moved the range to %x to %x", got.FromCapture, got.SeenCapture)
	}
	w.now += 2 * frame
	w.rtp += 2 * samples
	// Losing venue time starts a new range.
	w.venue.Valid = false
	start := w.captureClock()
	if got := w.send().Status; got.FromCapture != start || got.SeenCapture != start {
		t.Fatalf("range %x to %x after a change, want it to start at %x", got.FromCapture, got.SeenCapture, start)
	}
}

func TestVenueTimeChanges(t *testing.T) {
	const limit = 20 * time.Millisecond
	cases := map[string]struct {
		change   func(v *Venue)
		state    State
		reason   Reason
		timeline uint64
	}{
		"small correction":    {func(v *Venue) { v.UTC = v.UTC.Add(limit) }, StateMapped, "", 1},
		"jump forward":        {func(v *Venue) { v.UTC = v.UTC.Add(limit + 1) }, StateMapped, "", 2},
		"jump back":           {func(v *Venue) { v.UTC = v.UTC.Add(-limit - 1) }, StateMapped, "", 2},
		"new client timeline": {func(v *Venue) { v.Timeline++ }, StateMapped, "", 2},
		"holdover":            {func(v *Venue) { v.Holdover = true }, StateHoldover, "", 1},
		"lost":                {func(v *Venue) { v.Valid = false }, StateUnmapped, ReasonNoVenueTime, 1},
		"just reliable":       {func(v *Venue) { v.Uncertainty = 90*time.Millisecond - 1 }, StateMapped, "", 1},
		"unreliable":          {func(v *Venue) { v.Uncertainty = 90 * time.Millisecond }, StateUnmapped, ReasonUnreliable, 1},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			w.send()
			before := w.venue.UTC
			tc.change(&w.venue)
			// The truth of the simulation follows venue time.
			w.skew -= w.venue.UTC.Sub(before)
			w.utc = w.venue.UTC
			// Only the newest packet may support the estimate, so that
			// drift adds nothing.
			w.delay = 0
			got := w.send().Status
			want(t, got, tc.state, tc.reason, 1, tc.timeline)
		})
	}
}

// Venue time that returns unchanged continues the timeline.
func TestVenueTimeReturns(t *testing.T) {
	w := newWorld(t)
	w.send()
	w.venue.Valid = false
	w.sendFor(time.Second)
	w.venue.Valid = true
	want(t, w.send().Status, StateMapped, "", 1, 1)
}

func TestStreamBreaks(t *testing.T) {
	cases := map[string]struct {
		change func(w *world)
		stream uint64
	}{
		"capture clock steps back":    {func(w *world) { w.skew -= time.Second }, 2},
		"capture clock steps forward": {func(w *world) { w.skew += time.Second }, 2},
		"small capture correction":    {func(w *world) { w.skew += 5 * time.Millisecond }, 1},
		"new SSRC":                    {func(w *world) { w.ssrc++ }, 2},
		"pause of the source":         {func(w *world) { w.now += 5 * time.Second; w.rtp += 500 * samples }, 2},
		"lost packets":                {func(w *world) { w.now += 500 * time.Millisecond; w.rtp += 50 * samples }, 1},
		"takeover":                    {func(w *world) { w.mapper.EndSource(); w.mapper.StartSource(); w.skew = time.Hour }, 2},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			w := newWorld(t)
			w.sendFor(time.Second)
			tc.change(w)
			want(t, w.send().Status, StateMapped, "", tc.stream, 1)
		})
	}
}

// A better estimate may correct the first one within the limit. A larger
// correction breaks the playback timeline of a phone.
func TestLargeEstimateCorrectionStartsTimeline(t *testing.T) {
	for _, tc := range []struct {
		first time.Duration
		want  uint64
	}{{20 * time.Millisecond, 1}, {21 * time.Millisecond, 2}} {
		mapper, err := New(testConfig())
		if err != nil {
			t.Fatal(err)
		}
		mapper.StartSource()
		w := &world{t: t, mapper: mapper, utc: time.Date(2026, 12, 29, 20, 0, 0, 0, time.UTC), now: time.Hour}
		w.venue = Venue{Valid: true, UTC: w.utc, Uncertainty: venueUnc, Epoch: 1, Timeline: 1}
		observe := func(delay time.Duration) Status {
			got := mapper.Observe(Packet{Arrival: w.now + delay, RTP: w.rtp, Capture: w.captureClock(), HasCapture: true}, w.venue)
			w.now += frame
			w.rtp += samples
			return got.Status
		}
		observe(tc.first)
		if got := observe(0); got.Timeline != tc.want {
			t.Fatalf("timeline %d after a correction of %v, want %d", got.Timeline, tc.first, tc.want)
		}
	}
}

func TestSilenceAndSourceEnd(t *testing.T) {
	w := newWorld(t)
	w.send()
	at := func(after time.Duration) Status { return w.mapper.Status(w.now-frame+w.delay+after, w.venue) }
	want(t, at(10*time.Second), StateMapped, "", 1, 1)
	want(t, at(10*time.Second+1), StateHoldover, "", 1, 1)
	want(t, at(60*time.Second), StateHoldover, "", 1, 1)
	want(t, at(60*time.Second+1), StateUnmapped, ReasonNoSource, 1, 1)
	w.mapper.EndSource()
	if got := at(0); got.State != StateUnmapped || got.Reason != ReasonNoSource || got.HasCapture {
		t.Fatalf("status after the source ended %+v, want no_source without a range", got)
	}
}

func TestSourceWithoutCaptureTime(t *testing.T) {
	w := newWorld(t)
	plain := func() Result {
		result := w.mapper.Observe(Packet{Arrival: w.now, SSRC: w.ssrc, RTP: w.rtp}, w.venue)
		w.now += frame
		w.rtp += samples
		return result
	}
	got := plain()
	want(t, got.Status, StateUnmapped, ReasonNoCaptureTime, 1, 1)
	if got.HasOffset || got.Status.HasCapture {
		t.Fatalf("result %+v without capture time carries capture data", got)
	}
	// A source may stamp only some packets. The others get no offset,
	// and the state does not flap.
	w.send()
	if got := plain(); got.HasOffset || got.Status.State != StateMapped {
		t.Fatalf("result %+v for one packet without capture time, want mapped without an offset", got)
	}
	for range 6001 {
		got = plain()
	}
	want(t, got.Status, StateUnmapped, ReasonNoCaptureTime, 1, 1)
}

func TestMappingAcrossNTPEra(t *testing.T) {
	w := newWorld(t)
	w.utc = time.Date(2036, 2, 7, 6, 28, 15, 0, time.UTC).Add(-w.now)
	w.venue.UTC = w.utc
	w.skew = 300 * time.Millisecond
	want(t, w.sendFor(3*time.Second).Status, StateMapped, "", 1, 1)
}

func TestStatusBeforeFirstSource(t *testing.T) {
	mapper, err := New(testConfig())
	if err != nil {
		t.Fatal(err)
	}
	want(t, mapper.Status(time.Second, Venue{}), StateUnmapped, ReasonNoSource, 0, 0)
}

func TestNewRejectsInvalidConfig(t *testing.T) {
	cases := map[string]func(*Config){
		"no sample rate":        func(c *Config) { c.SampleRateHz = 0 },
		"no forward jump":       func(c *Config) { c.MaxForwardJump = 0 },
		"negative reorder":      func(c *Config) { c.ReorderWindow = -1 },
		"no jump limit":         func(c *Config) { c.JumpLimit = 0 },
		"no delay bound":        func(c *Config) { c.DelayBound = 0 },
		"no window":             func(c *Config) { c.Window = 0 },
		"holdover below window": func(c *Config) { c.Holdover = c.Window - 1 },
		"negative warm-up":      func(c *Config) { c.WarmUp = -1 },
		"warm-up above window":  func(c *Config) { c.WarmUp = c.Window + 1 },
		"no uncertainty limit":  func(c *Config) { c.MaxUncertainty = 0 },
		"drift too large":       func(c *Config) { c.SourceDriftPPM = 1_000_001 },
	}
	for name, mutate := range cases {
		cfg := testConfig()
		mutate(&cfg)
		if _, err := New(cfg); !errors.Is(err, ErrInvalidConfig) {
			t.Errorf("%s: New() error = %v, want %v", name, err, ErrInvalidConfig)
		}
	}
}

func TestUncertaintyGrowsWithSourceDrift(t *testing.T) {
	w := newWorld(t)
	first := w.send().Status.Uncertainty
	if want := 10*time.Millisecond + venueUnc; first != want {
		t.Fatalf("uncertainty %v for a fresh estimate, want %v", first, want)
	}
	// 50 seconds at 100 ppm add 5 ms.
	at := w.now - frame + w.delay + 50*time.Second
	if got := w.mapper.Status(at, w.venue).Uncertainty; got != first+5*time.Millisecond {
		t.Fatalf("uncertainty %v after 50 s of silence, want %v", got, first+5*time.Millisecond)
	}
}

func newWarmUpWorld(t *testing.T) *world {
	t.Helper()
	w := newWorld(t)
	cfg := testConfig()
	cfg.WarmUp = time.Second
	mapper, err := New(cfg)
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	mapper.StartSource()
	w.mapper = mapper
	return w
}

// wantWarmUp checks one second of warm-up and the mapping after it.
func (w *world) wantWarmUp(stream uint64) {
	w.t.Helper()
	for range 100 {
		want(w.t, w.send().Status, StateUnmapped, ReasonWarmingUp, stream, 1)
	}
	start := w.captureClock()
	got := w.send().Status
	want(w.t, got, StateMapped, "", stream, 1)
	if got.FromCapture != start {
		w.t.Fatalf("mapped range starts at %x, want %x", got.FromCapture, start)
	}
}

func TestWarmUpDelaysMapping(t *testing.T) {
	w := newWarmUpWorld(t)
	w.wantWarmUp(1)
	w.sendFor(time.Second)
	// A step of the source clock discards the estimate.
	w.skew += time.Hour
	w.wantWarmUp(2)
	w.mapper.EndSource()
	w.mapper.StartSource()
	w.wantWarmUp(3)
}

// Early packets beyond the delay bound must not reach a phone, and the
// correction during the warm-up breaks no timeline.
func TestWarmUpHidesSlowStart(t *testing.T) {
	w := newWarmUpWorld(t)
	w.delay = 200 * time.Millisecond
	w.sendFor(500 * time.Millisecond)
	w.delay = 10 * time.Millisecond
	want(t, w.sendFor(time.Second).Status, StateMapped, "", 1, 1)
}

func TestWarmUpReportsMissingVenueTimeFirst(t *testing.T) {
	w := newWarmUpWorld(t)
	w.venue.Valid = false
	want(t, w.send().Status, StateUnmapped, ReasonNoVenueTime, 1, 0)
	// Packets support the estimate meanwhile.
	w.sendFor(time.Second)
	w.venue.Valid = true
	want(t, w.send().Status, StateMapped, "", 1, 1)
}
