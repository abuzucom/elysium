// Package capturemap maps source capture time to venue UTC (D-010) as
// docs/contracts/mapping-quality-v0.md defines it.
//
// Three clocks meet here. Capture time follows the clock of the source.
// Arrival follows the monotonic clock of the gateway. Venue UTC comes
// from the venue time daemon and refers to the same monotonic clock.
package capturemap

import (
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/abuzucom/elysium/gateway/internal/rtptime"
)

// ErrInvalidConfig reports an unusable configuration.
var ErrInvalidConfig = errors.New("capturemap: invalid configuration")

const partsPerMillion = 1_000_000

// State is the mapping state of the contract.
type State string

// Reason says why the state is unmapped. It is empty otherwise.
type Reason string

// States and reasons as the contract spells them.
const (
	StateMapped   State = "mapped"
	StateHoldover State = "holdover"
	StateUnmapped State = "unmapped"

	ReasonNoSource      Reason = "no_source"
	ReasonNoCaptureTime Reason = "no_capture_time"
	ReasonNoVenueTime   Reason = "no_venue_time"
	ReasonWarmingUp     Reason = "warming_up"
	ReasonUnreliable    Reason = "unreliable"
)

// Config configures a Mapper. All limits are experimental.
type Config struct {
	SampleRateHz uint32
	// ReorderWindow and MaxForwardJump bound RTP timestamp steps within
	// one stream epoch.
	ReorderWindow  time.Duration
	MaxForwardJump time.Duration
	// JumpLimit is the largest change of the mapping within one timeline.
	// It is also the largest disagreement between capture time and RTP
	// time within one stream epoch.
	JumpLimit time.Duration
	// DelayBound is the largest delay between capture and arrival that
	// the least delayed packet of a window may have.
	DelayBound time.Duration
	// Window is how long a packet may support the estimate.
	Window time.Duration
	// WarmUp is how long packets of a new stream epoch must support the
	// estimate before the mapping starts. Zero maps at once.
	WarmUp time.Duration
	// Holdover is how long the last estimate lives without new support.
	Holdover time.Duration
	// MaxUncertainty makes the mapping unreliable once reached.
	MaxUncertainty time.Duration
	// SourceDriftPPM bounds the drift between the source clock and the
	// monotonic clock.
	SourceDriftPPM uint32
}

func (cfg Config) validate() error {
	switch {
	case cfg.JumpLimit <= 0 || cfg.DelayBound <= 0 || cfg.Window <= 0 || cfg.MaxUncertainty <= 0:
		return fmt.Errorf("%w: jump limit, delay bound, window, and uncertainty limit must be positive", ErrInvalidConfig)
	case cfg.WarmUp < 0 || cfg.WarmUp > cfg.Window:
		return fmt.Errorf("%w: warm-up must be zero to the window", ErrInvalidConfig)
	case cfg.Holdover < cfg.Window:
		return fmt.Errorf("%w: holdover below window", ErrInvalidConfig)
	case cfg.SourceDriftPPM > partsPerMillion:
		return fmt.Errorf("%w: drift above %d ppm", ErrInvalidConfig, partsPerMillion)
	}
	return nil
}

// Venue is one venue time estimate.
type Venue struct {
	// Valid is false without usable venue time.
	Valid    bool
	Holdover bool
	// UTC held at the monotonic reading At.
	UTC         time.Time
	At          time.Duration
	Uncertainty time.Duration
	// Epoch is the number of the daemon.
	Epoch uint64
	// Timeline is the count of the venue time client (client rule 9).
	Timeline uint64
}

// Packet is the timing of one program packet.
type Packet struct {
	Arrival time.Duration
	SSRC    uint32
	// RTP is the RTP timestamp.
	RTP uint32
	// Capture is the NTP Q32.32 capture time. HasCapture is false when
	// the packet carries none.
	Capture    uint64
	HasCapture bool
}

// Status describes the mapping as the quality message reports it.
type Status struct {
	State  State
	Reason Reason
	// Uncertainty and VenueEpoch are zero when unmapped.
	Uncertainty time.Duration
	VenueEpoch  uint64
	StreamEpoch uint64
	Timeline    uint64
	// FromCapture and SeenCapture are the range the status covers. They
	// are valid when HasCapture is true.
	HasCapture  bool
	FromCapture uint64
	SeenCapture uint64
}

// SameRun reports whether both statuses belong to one capture range. A
// quality message announces every status that does not continue the run.
func (s Status) SameRun(other Status) bool {
	return s.State == other.State && s.Reason == other.Reason &&
		s.StreamEpoch == other.StreamEpoch && s.Timeline == other.Timeline
}

// Result is the mapping of one packet.
type Result struct {
	Status Status
	// Offset is the signed Q32.32 difference from capture time to venue
	// UTC. It is valid when HasOffset is true.
	Offset    int64
	HasOffset bool
}

// support is one packet that may carry the least delay. lag is its
// arrival minus its capture time since the reference of the epoch.
type support struct {
	arrival time.Duration
	lag     time.Duration
}

// Mapper maps the packets of one program across its sources. It is safe
// for concurrent use.
type Mapper struct {
	cfg Config

	mu          sync.Mutex
	streamEpoch uint64
	timeline    uint64

	// unwrapper is nil without a source.
	unwrapper  *rtptime.Unwrapper
	hasPacket  bool
	lastPacket time.Duration

	// The fields below belong to the current stream epoch. reference is
	// the first capture time.
	hasCapture bool
	reference  uint64
	// supportedSince is the arrival of the first supporting packet.
	supportedSince time.Duration
	lastCapture    time.Duration
	newest         uint64
	newestRTP      int64
	// supports holds candidates for the least lag, oldest first, with
	// rising lag. The first one is the least.
	supports []support
	// origin is the venue UTC of reference in the latest mapping.
	origin    time.Time
	hasOrigin bool

	// venueBase is the venue UTC at monotonic zero.
	venueBase     time.Time
	venueTimeline uint64
	hasVenue      bool

	last Status
}

// New validates cfg and returns a Mapper without a source.
func New(cfg Config) (*Mapper, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	if _, err := newUnwrapper(cfg); err != nil {
		return nil, fmt.Errorf("%w: %w", ErrInvalidConfig, err)
	}
	return &Mapper{cfg: cfg}, nil
}

func newUnwrapper(cfg Config) (*rtptime.Unwrapper, error) {
	return rtptime.NewUnwrapper(rtptime.UnwrapperConfig{
		SampleRateHz:   cfg.SampleRateHz,
		ReorderWindow:  cfg.ReorderWindow,
		MaxForwardJump: cfg.MaxForwardJump,
	})
}

// StartSource announces a new source. Its first packet starts a stream
// epoch.
func (m *Mapper) StartSource() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.dropSourceLocked()
	// New accepted the same configuration, so this cannot fail.
	m.unwrapper, _ = newUnwrapper(m.cfg)
}

// EndSource announces that no source feeds the program.
func (m *Mapper) EndSource() {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.dropSourceLocked()
}

func (m *Mapper) dropSourceLocked() {
	m.unwrapper = nil
	m.hasPacket = false
	m.dropCaptureLocked()
}

func (m *Mapper) dropCaptureLocked() {
	m.hasCapture = false
	m.hasOrigin = false
	m.supports = m.supports[:0]
}

// Observe maps one packet. venue should be read after the packet
// arrived. A packet without a started source maps to nothing.
func (m *Mapper) Observe(packet Packet, venue Venue) Result {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.trackVenueLocked(venue)
	if m.unwrapper == nil {
		return Result{Status: m.statusLocked(packet.Arrival, venue, nil)}
	}
	m.hasPacket, m.lastPacket = true, packet.Arrival
	placed := m.unwrapper.Observe(packet.SSRC, packet.RTP)
	if placed.NewEpoch {
		m.streamEpoch++
		m.dropCaptureLocked()
	}
	if !packet.HasCapture {
		return Result{Status: m.statusLocked(packet.Arrival, venue, nil)}
	}
	m.trackCaptureLocked(packet, placed.ExtendedTimestamp)
	status := m.statusLocked(packet.Arrival, venue, &packet.Capture)
	if status.State == StateUnmapped {
		return Result{Status: status}
	}
	return Result{Status: status, Offset: int64(rtptime.EncodeNTPTime(m.origin) - m.reference), HasOffset: true}
}

// Status returns the mapping state at a monotonic reading. It finds
// changes that no packet causes, such as silence.
func (m *Mapper) Status(at time.Duration, venue Venue) Status {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.trackVenueLocked(venue)
	return m.statusLocked(at, venue, nil)
}

// trackVenueLocked starts a timeline when venue time does not continue.
func (m *Mapper) trackVenueLocked(venue Venue) {
	if !venue.Valid {
		return
	}
	base := venue.UTC.Add(-venue.At)
	if !m.hasVenue || venue.Timeline != m.venueTimeline || base.Sub(m.venueBase).Abs() > m.cfg.JumpLimit {
		m.timeline++
		// The comparison of origins would count the same jump again.
		m.hasOrigin = false
	}
	m.venueBase, m.venueTimeline, m.hasVenue = base, venue.Timeline, true
}

// trackCaptureLocked adds a packet to the estimate. A step of the source
// clock against RTP time starts a stream epoch, because it breaks the
// order of capture times.
func (m *Mapper) trackCaptureLocked(packet Packet, extended int64) {
	if m.hasCapture {
		elapsed := time.Duration((extended - m.newestRTP) * int64(time.Second) / int64(m.cfg.SampleRateHz))
		if (captureBetween(m.newest, packet.Capture) - elapsed).Abs() > m.cfg.JumpLimit {
			m.streamEpoch++
			m.dropCaptureLocked()
		}
	}
	if !m.hasCapture {
		m.hasCapture = true
		m.reference, m.newest, m.newestRTP = packet.Capture, packet.Capture, extended
		m.supportedSince = packet.Arrival
	}
	if extended > m.newestRTP {
		m.newest, m.newestRTP = packet.Capture, extended
	}
	m.lastCapture = packet.Arrival

	lag := packet.Arrival - captureBetween(m.reference, packet.Capture)
	expired := 0
	for expired < len(m.supports) && packet.Arrival-m.supports[expired].arrival > m.cfg.Window {
		expired++
	}
	m.supports = append(m.supports[:0], m.supports[expired:]...)
	for len(m.supports) > 0 && m.supports[len(m.supports)-1].lag >= lag {
		m.supports = m.supports[:len(m.supports)-1]
	}
	m.supports = append(m.supports, support{arrival: packet.Arrival, lag: lag})
}

// statusLocked decides the state and keeps the capture range. capture is
// the capture time of the packet at hand, or nil.
func (m *Mapper) statusLocked(at time.Duration, venue Venue, capture *uint64) Status {
	status := m.assessLocked(at, venue)
	status.StreamEpoch = m.streamEpoch
	status.Timeline = m.timeline
	status.HasCapture = m.hasCapture
	if m.hasCapture {
		status.SeenCapture = m.newest
		switch {
		case status.SameRun(m.last) && m.last.HasCapture:
			status.FromCapture = m.last.FromCapture
		case capture != nil:
			status.FromCapture = *capture
		default:
			status.FromCapture = m.newest
		}
	}
	m.last = status
	return status
}

// assessLocked returns the state, the reason, and the uncertainty. It
// updates origin and starts a timeline when the mapping jumps.
func (m *Mapper) assessLocked(at time.Duration, venue Venue) Status {
	unmapped := func(reason Reason) Status { return Status{State: StateUnmapped, Reason: reason} }
	switch {
	case !m.hasPacket || at-m.lastPacket > m.cfg.Holdover:
		return unmapped(ReasonNoSource)
	case !m.hasCapture || at-m.lastCapture > m.cfg.Holdover:
		return unmapped(ReasonNoCaptureTime)
	case !venue.Valid:
		return unmapped(ReasonNoVenueTime)
	case m.cfg.WarmUp > 0 && m.lastCapture-m.supportedSince < m.cfg.WarmUp:
		return unmapped(ReasonWarmingUp)
	}
	least := m.supports[0]
	halfBound := m.cfg.DelayBound - m.cfg.DelayBound/2
	uncertainty := halfBound + venue.Uncertainty + driftOver(at-least.arrival, m.cfg.SourceDriftPPM)
	if uncertainty >= m.cfg.MaxUncertainty {
		return unmapped(ReasonUnreliable)
	}
	origin := m.venueBase.Add(least.lag - halfBound)
	if m.hasOrigin && origin.Sub(m.origin).Abs() > m.cfg.JumpLimit {
		m.timeline++
	}
	m.origin, m.hasOrigin = origin, true
	status := Status{State: StateMapped, Uncertainty: uncertainty, VenueEpoch: venue.Epoch}
	if venue.Holdover || at-m.lastCapture > m.cfg.Window {
		status.State = StateHoldover
	}
	return status
}

// captureBetween returns the time from one NTP Q32.32 value to another.
// The wraparound difference stays correct across NTP eras. Rounding to
// the nearest nanosecond undoes the truncation of the encoding.
func captureBetween(from, to uint64) time.Duration {
	const fractionBits = 32
	step := int64(to - from)
	seconds, fraction := step>>fractionBits, step&(1<<fractionBits-1)
	nanos := (fraction*int64(time.Second) + 1<<(fractionBits-1)) >> fractionBits
	return time.Duration(seconds)*time.Second + time.Duration(nanos)
}

// driftOver returns the drift bound over d, rounded up. The split
// multiplication cannot overflow for ppm up to one million.
func driftOver(d time.Duration, ppm uint32) time.Duration {
	d = max(d, 0)
	whole, rest, scale := int64(d)/partsPerMillion, int64(d)%partsPerMillion, int64(ppm)
	return time.Duration(whole*scale + (rest*scale+partsPerMillion-1)/partsPerMillion)
}
