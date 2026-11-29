package admission

import (
	"context"
	"fmt"
	"time"
)

// Experimental values (docs/backlog.md).
const (
	// ExpirySweepInterval is the wait between expiry sweep passes. Removal
	// at an admission end can lag by up to one interval plus one pass.
	ExpirySweepInterval = 15 * time.Second
	// ExpirySweepLinger keeps an event in the sweep after its end plus
	// grace, so the sweeps that remove its last devices still run.
	ExpirySweepLinger = 15 * time.Minute
)

// SweeperConfig wires an ExpirySweeper. Every field is required.
type SweeperConfig struct {
	Service *Service
	// Interval is the wait between the end of one sweep pass and the start
	// of the next. Production code passes ExpirySweepInterval.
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

// Run sweeps at once, then waits Interval after each pass ends before the
// next, until ctx ends, and returns ctx.Err(). The wait follows the end of
// a pass, so a slow room service still gets a full interval of rest.
func (w *ExpirySweeper) Run(ctx context.Context) error {
	for {
		w.SweepOnce(ctx)
		// A fresh timer per wait carries no expiry left over from a long
		// pass, so the full interval always follows the pass.
		if err := waitInterval(ctx, w.cfg.Interval); err != nil {
			return err
		}
	}
}

// waitInterval waits for d or until ctx ends, and returns ctx.Err() when
// ctx ends first.
func waitInterval(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}
