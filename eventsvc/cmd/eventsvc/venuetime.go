package main

import (
	"context"
	"errors"
	"log/slog"

	"github.com/abuzucom/elysium/common/rawclock"
	"github.com/abuzucom/elysium/common/venueclient"
	"github.com/abuzucom/elysium/eventsvc/internal/admission"
)

// validateVenueTimeFlags checks that the venue time flags fit together.
func validateVenueTimeFlags(cfg config) error {
	files := cfg.venueTimeFiles
	if cfg.venueTimeAddr == "" {
		if files != (venueclient.Files{}) {
			return errors.New("-venue-time-cert-file, -venue-time-key-file, and -venue-time-ca-file require -venue-time-addr")
		}
		return nil
	}
	if files.Cert == "" || files.Key == "" || files.CA == "" {
		return errors.New("-venue-time-addr requires -venue-time-cert-file, -venue-time-key-file, and -venue-time-ca-file")
	}
	if cfg.devSystemClock {
		return errors.New("-dev-system-clock and -venue-time-addr exclude each other")
	}
	return nil
}

// daemonClock reads venue time from the venue time daemon.
type daemonClock struct{ client *venueclient.Client }

func (c daemonClock) Now() admission.VenueTime {
	estimate := c.client.Now()
	state := admission.SyncStateUnsynchronized
	switch estimate.State {
	case venueclient.StateSynchronized:
		state = admission.SyncStateSynchronized
	case venueclient.StateHoldover:
		state = admission.SyncStateHoldover
	}
	return admission.VenueTime{UTC: estimate.UTC, Uncertainty: estimate.Uncertainty, State: state}
}

// venueTime is the clock of the process and the client that feeds it.
type venueTime struct {
	clock admission.VenueClock
	// client is nil without a venue time daemon.
	client *venueclient.Client
}

// newVenueTime builds the clock the configuration asks for. It contacts
// no daemon yet.
func newVenueTime(cfg config, logger *slog.Logger) (venueTime, error) {
	if cfg.venueTimeAddr == "" {
		return venueTime{clock: localClock(cfg, logger)}, nil
	}
	tlsConfig, err := venueclient.LoadTLS(cfg.venueTimeFiles)
	if err != nil {
		return venueTime{}, err
	}
	monotonic, err := rawclock.New()
	if err != nil {
		return venueTime{}, err
	}
	client, err := venueclient.New(venueclient.Config{
		Addr:         cfg.venueTimeAddr,
		TLS:          tlsConfig,
		Monotonic:    monotonic,
		Interval:     venueclient.DefaultInterval,
		Timeout:      venueclient.DefaultTimeout,
		MaxRoundTrip: venueclient.DefaultMaxRoundTrip,
		MaxAge:       venueclient.DefaultMaxAge,
		MaxDriftPPM:  venueclient.DefaultMaxDriftPPM,
		Logger:       logger,
	})
	if err != nil {
		return venueTime{}, err
	}
	return venueTime{clock: daemonClock{client: client}, client: client}, nil
}

// start runs the client in the background. The returned function stops
// it and waits for its end.
func (v venueTime) start(ctx context.Context) (stop func()) {
	if v.client == nil {
		return func() {}
	}
	ctx, cancel := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() {
		defer close(done)
		v.client.Run(ctx)
	}()
	return func() {
		cancel()
		<-done
	}
}
