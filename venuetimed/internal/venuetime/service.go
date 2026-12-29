package venuetime

import (
	"fmt"
	"sync"
	"time"
)

// Source identifies an authoritative venue time source.
type Source uint8

// Time sources in ascending priority order.
const (
	SourceNone Source = iota
	SourceNTP
	SourceGPS
)

// String returns a stable lowercase name for logs.
func (s Source) String() string {
	switch s {
	case SourceNTP:
		return "ntp"
	case SourceGPS:
		return "gps"
	default:
		return "none"
	}
}

// State describes the quality of the venue UTC estimate.
type State uint8

// Estimate states.
const (
	// StateUnsynchronized means no usable reference exists.
	StateUnsynchronized State = iota
	// StateSynchronized means the latest reference is within FreshLimit.
	StateSynchronized
	// StateHoldover means the estimate extends an older reference with
	// monotonic elapsed time and bounded drift.
	StateHoldover
)

// String returns a stable lowercase name for logs.
func (s State) String() string {
	switch s {
	case StateSynchronized:
		return "synchronized"
	case StateHoldover:
		return "holdover"
	default:
		return "unsynchronized"
	}
}

// ServiceConfig configures a Service. All limits are experimental.
type ServiceConfig struct {
	// Monotonic returns elapsed time on a monotonic clock.
	Monotonic func() time.Duration
	// FreshLimit bounds the reference age for StateSynchronized.
	FreshLimit time.Duration
	// HoldoverLimit bounds the reference age for StateHoldover.
	HoldoverLimit time.Duration
	// MaxDriftPPM bounds local oscillator drift during holdover.
	MaxDriftPPM uint32
	// StepThreshold is the largest correction applied within an epoch.
	// Larger corrections start a new epoch instead of silently
	// rewriting the timeline.
	StepThreshold time.Duration
	// InitialEpoch is the latest epoch of an earlier run. Zero starts
	// the count from the beginning.
	InitialEpoch uint64
	// StoreEpoch makes a new epoch durable before any estimate carries
	// it. Nil keeps the epoch in memory only.
	StoreEpoch func(epoch uint64) error
}

func (cfg ServiceConfig) validate() error {
	switch {
	case cfg.Monotonic == nil:
		return fmt.Errorf("%w: monotonic clock required", ErrInvalidConfig)
	case cfg.FreshLimit <= 0:
		return fmt.Errorf("%w: fresh limit must be positive", ErrInvalidConfig)
	case cfg.HoldoverLimit < cfg.FreshLimit:
		return fmt.Errorf("%w: holdover limit below fresh limit", ErrInvalidConfig)
	case cfg.MaxDriftPPM > partsPerMillion:
		return fmt.Errorf("%w: drift above %d ppm", ErrInvalidConfig, partsPerMillion)
	case cfg.StepThreshold <= 0:
		return fmt.Errorf("%w: step threshold must be positive", ErrInvalidConfig)
	}
	return nil
}

// Reference is one validated UTC observation from a time source.
type Reference struct {
	Source Source
	// UTC is the observed instant. It must carry the UTC location.
	UTC time.Time
	// Monotonic is the monotonic reading at which UTC held.
	Monotonic time.Duration
	// Uncertainty bounds the error of UTC at Monotonic.
	Uncertainty time.Duration
}

// Estimate is the current venue UTC estimate.
type Estimate struct {
	// UTC is zero when State is StateUnsynchronized.
	UTC         time.Time
	Uncertainty time.Duration
	State       State
	Source      Source
	// Epoch identifies a continuous UTC timeline. It starts at 1 and
	// increments on every step or resynchronization after loss.
	Epoch uint64
}

// UpdateResult reports how a reference changed the timeline.
type UpdateResult struct {
	Epoch uint64
	// Stepped reports a correction beyond StepThreshold.
	Stepped bool
	// Correction is the reference UTC minus the prior estimate.
	Correction time.Duration
}

// Service estimates venue UTC from one authoritative source at a time.
// It is safe for concurrent use.
type Service struct {
	cfg ServiceConfig

	// updateMu serializes updates. It is held while StoreEpoch runs, and
	// mu is not, so a slow disk never blocks Now.
	updateMu sync.Mutex

	mu     sync.Mutex
	ref    Reference
	hasRef bool
	epoch  uint64
}

// NewService validates cfg and returns an unsynchronized Service.
func NewService(cfg ServiceConfig) (*Service, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	return &Service{cfg: cfg, epoch: cfg.InitialEpoch}, nil
}

// Now returns the venue UTC estimate at the current monotonic reading.
func (s *Service) Now() Estimate {
	now := s.cfg.Monotonic()
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.estimateLocked(now)
}

func (s *Service) estimateLocked(at time.Duration) Estimate {
	if !s.hasRef {
		return Estimate{State: StateUnsynchronized, Source: s.ref.Source, Epoch: s.epoch}
	}
	elapsed := at - s.ref.Monotonic
	state := s.stateFor(elapsed)
	if state == StateUnsynchronized {
		return Estimate{State: state, Source: s.ref.Source, Epoch: s.epoch}
	}
	return Estimate{
		UTC:         s.ref.UTC.Add(elapsed),
		Uncertainty: s.ref.Uncertainty + ScaleByPPM(elapsed, s.cfg.MaxDriftPPM),
		State:       state,
		Source:      s.ref.Source,
		Epoch:       s.epoch,
	}
}

func (s *Service) stateFor(elapsed time.Duration) State {
	switch {
	case elapsed <= s.cfg.FreshLimit:
		return StateSynchronized
	case elapsed <= s.cfg.HoldoverLimit:
		return StateHoldover
	default:
		return StateUnsynchronized
	}
}

// Update applies a reference. A lower-priority source cannot replace a
// fresh higher-priority source. Corrections beyond StepThreshold start a
// new epoch.
//
// A new epoch goes through StoreEpoch first. The service reports
// unsynchronized until the store succeeds. When it fails, Update returns
// the error, and the reference has no effect.
func (s *Service) Update(ref Reference) (UpdateResult, error) {
	s.updateMu.Lock()
	defer s.updateMu.Unlock()
	now := s.cfg.Monotonic()
	if err := validateReference(ref, now); err != nil {
		return UpdateResult{}, err
	}
	result, err := s.plan(ref, now)
	if err != nil {
		return UpdateResult{}, err
	}
	if result.startsEpoch && s.cfg.StoreEpoch != nil {
		if err := s.cfg.StoreEpoch(result.Epoch); err != nil {
			return UpdateResult{}, fmt.Errorf("venuetime: store epoch: %w", err)
		}
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.ref = ref
	s.hasRef = true
	s.epoch = result.Epoch
	return result.UpdateResult, nil
}

// plannedUpdate is the effect a reference will have.
type plannedUpdate struct {
	UpdateResult
	startsEpoch bool
}

// plan checks whether ref may replace the current reference and decides
// its epoch. When ref ends the current timeline, plan already withdraws
// the old estimate.
func (s *Service) plan(ref Reference, now time.Duration) (plannedUpdate, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.hasRef && ref.Monotonic < s.ref.Monotonic {
		return plannedUpdate{}, ErrStaleReference
	}
	current := s.estimateLocked(now)
	if current.State == StateSynchronized && ref.Source < current.Source {
		return plannedUpdate{}, fmt.Errorf("%w: %v while %v is fresh", ErrLowerPriority, ref.Source, current.Source)
	}

	result := s.assessLocked(ref)
	if result.startsEpoch {
		s.hasRef = false
	}
	return result, nil
}

// assessLocked decides whether ref continues the current epoch.
func (s *Service) assessLocked(ref Reference) plannedUpdate {
	prior := s.estimateLocked(ref.Monotonic)
	if prior.State == StateUnsynchronized {
		// No continuous timeline exists to correct.
		return plannedUpdate{UpdateResult: UpdateResult{Epoch: s.epoch + 1}, startsEpoch: true}
	}
	correction := ref.UTC.Sub(prior.UTC)
	stepped := absDuration(correction) > s.cfg.StepThreshold
	epoch := s.epoch
	if stepped {
		epoch++
	}
	return plannedUpdate{
		UpdateResult: UpdateResult{Epoch: epoch, Stepped: stepped, Correction: correction},
		startsEpoch:  stepped,
	}
}

func validateReference(ref Reference, now time.Duration) error {
	switch {
	case ref.Source != SourceGPS && ref.Source != SourceNTP:
		return fmt.Errorf("%w: unknown source %d", ErrInvalidReference, ref.Source)
	case !isUTC(ref.UTC):
		return fmt.Errorf("%w: instant must carry the UTC location", ErrInvalidReference)
	case ref.Uncertainty < 0:
		return fmt.Errorf("%w: negative uncertainty", ErrInvalidReference)
	case ref.Monotonic > now:
		return fmt.Errorf("%w: monotonic reading in the future", ErrInvalidReference)
	}
	return nil
}
