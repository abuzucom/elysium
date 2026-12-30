package main

import (
	"context"
	"errors"
	"log/slog"
	"time"

	"github.com/abuzucom/elysium/venuetimed/internal/ntp"
	"github.com/abuzucom/elysium/venuetimed/internal/venuetime"
)

// watchInterval is how often the poller looks for a state change that no
// round causes, such as the start of holdover.
const watchInterval = 250 * time.Millisecond

// poller feeds the estimator from NTP rounds and logs every change.
type poller struct {
	client   *ntp.Client
	service  *venuetime.Service
	interval time.Duration
	logger   *slog.Logger
	// last is the estimate of the latest log line.
	last venuetime.Estimate
}

// run polls at once and then once per interval until ctx ends.
func (p *poller) run(ctx context.Context) {
	rounds := time.NewTicker(p.interval)
	defer rounds.Stop()
	watch := time.NewTicker(watchInterval)
	defer watch.Stop()
	p.poll(ctx)
	for {
		select {
		case <-ctx.Done():
			return
		case <-rounds.C:
			p.poll(ctx)
		case <-watch.C:
			p.logChange()
		}
	}
}

// poll runs one round and hands its reference to the estimator.
func (p *poller) poll(ctx context.Context) {
	round, err := p.client.Poll(ctx)
	if ctx.Err() != nil {
		return
	}
	for _, result := range round.Results {
		// The server asked for this gap. The refusal itself was logged.
		if result.Err != nil && !errors.Is(result.Err, ntp.ErrSlowed) && !errors.Is(result.Err, ntp.ErrStopped) {
			p.logger.Warn("NTP server failed", "server", result.Server, "error", result.Err)
		}
	}
	if err != nil {
		p.logger.Warn("NTP round failed", "error", err)
		p.logChange()
		return
	}
	update, err := p.service.Update(round.Reference)
	if err != nil {
		p.logger.Error("time reference not applied", "error", err)
		p.logChange()
		return
	}
	if update.Stepped {
		p.logger.Warn("venue time stepped", "correction", update.Correction, "epoch", update.Epoch)
	}
	p.logChange()
}

// logChange writes one line when the state, the source, or the epoch
// differs from the last line.
func (p *poller) logChange() {
	now := p.service.Now()
	if now.State == p.last.State && now.Source == p.last.Source && now.Epoch == p.last.Epoch {
		return
	}
	p.last = now
	level := slog.LevelInfo
	if now.State != venuetime.StateSynchronized {
		level = slog.LevelWarn
	}
	p.logger.Log(context.Background(), level, "venue time changed",
		"state", now.State.String(),
		"source", now.Source.String(),
		"epoch", now.Epoch,
		"uncertainty", now.Uncertainty,
	)
}
