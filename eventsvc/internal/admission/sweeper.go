package admission

import (
	"context"
	"fmt"
	"time"
)

// Experimental values (docs/backlog.md).
const (
	// ExpirySweepInterval is how often the expiry sweep loop runs. Removal
	// at an admission end can lag by up to one interval.
	ExpirySweepInterval = 15 * time.Second
	// ExpirySweepLinger keeps an event in the sweep after its end plus
	// grace, so the sweeps that remove its last devices still run.
	ExpirySweepLinger = 15 * time.Minute
)

// SweeperConfig wires an ExpirySweeper. Every field is required.
type SweeperConfig struct {
	Service *Service
	// Interval separates the start of one sweep pass from the next.
	// Production code passes ExpirySweepInterval.
	Interval time.Duration
	// OnError receives each sweep error with its event identifier. The
	// identifier is empty when the pass could not select events. The
	// server passes a function that logs the error.
	OnError func(eventID string, err error)
}

func (cfg SweeperConfig) validate() error {
	switch {
	case cfg.Service == nil:
		return fmt.Errorf("%w: service is required", ErrInvalidArgument)
	case cfg.Interval <= 0:
		return fmt.Errorf("%w: sweep interval must be positive", ErrInvalidArgument)
	case cfg.OnError == nil:
		return fmt.Errorf("%w: error callback is required", ErrInvalidArgument)
	}
	return nil
}

// ExpirySweeper runs ExpireAdmissions periodically for every event that
// needs it. It enforces admission ends and retries owed removals.
type ExpirySweeper struct {
	cfg SweeperConfig
}

// NewExpirySweeper validates the configuration and returns a sweeper.
func NewExpirySweeper(cfg SweeperConfig) (*ExpirySweeper, error) {
	if err := cfg.validate(); err != nil {
		return nil, err
	}
	return &ExpirySweeper{cfg: cfg}, nil
}

// SweepOnce sweeps every selected event once. A failure for one event is
// reported and does not stop the others. A cancelled context stops the
// pass before the next event.
func (w *ExpirySweeper) SweepOnce(ctx context.Context) {
	ids, err := w.cfg.Service.SweepEventIDs()
	if err != nil {
		w.cfg.OnError("", err)
		return
	}
	for _, eventID := range ids {
		if ctx.Err() != nil {
			return
		}
		if _, err := w.cfg.Service.ExpireAdmissions(ctx, eventID); err != nil {
			w.cfg.OnError(eventID, err)
		}
	}
}

// Run sweeps at once and then every Interval until ctx ends, and returns
// ctx.Err(). A pass that outlasts the interval delays the next one rather
// than overlapping it.
func (w *ExpirySweeper) Run(ctx context.Context) error {
	ticker := time.NewTicker(w.cfg.Interval)
	defer ticker.Stop()
	for {
		w.SweepOnce(ctx)
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-ticker.C:
		}
	}
}
