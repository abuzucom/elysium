package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"

	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/publish"
)

// errLiveKitLost reports that the publisher lost its room. The process
// exits on it, and a supervisor restarts the process (docs/decisions.md).
var errLiveKitLost = errors.New("LiveKit connection lost")

// Reasons a source session ended, as they appear in the log.
const (
	reasonReplaced = "replaced"
	reasonIdle     = "idle"
	reasonClosed   = "closed"
	reasonShutdown = "shutdown"
)

// programPublisher is the LiveKit side of the program. *publish.Publisher
// implements it.
type programPublisher interface {
	publish.RTPWriter
	// Lost closes at the first sign that the room connection is gone.
	Lost() <-chan struct{}
	Close()
}

// sessionAcceptor yields authenticated source sessions. *ingest.Gateway
// implements it.
type sessionAcceptor interface {
	Accept(ctx context.Context) (*ingest.Session, error)
}

// forwarding is one source session with the goroutine that copies its
// packets to the publisher.
type forwarding struct {
	session *ingest.Session
	cancel  context.CancelFunc
	// done yields the result of publish.Forward exactly once.
	done chan error
}

// acceptResult is one outcome of sessionAcceptor.Accept.
type acceptResult struct {
	session *ingest.Session
	err     error
}

// forwardProgram copies the packets of the newest source into the
// publisher until ctx ends. A newer source takes the program over from an
// earlier one. It returns nil on a clean shutdown. It returns an error
// when the publisher loses its room, when a write to the publisher fails,
// and when the acceptor fails.
func forwardProgram(ctx context.Context, acceptor sessionAcceptor, publisher programPublisher, logger *slog.Logger) error {
	return forwardMappedProgram(ctx, acceptor, publisher, nil, logger)
}

// forwardMappedProgram is forwardProgram with a capture time mapping. A
// nil mapping passes packets through unchanged.
func forwardMappedProgram(ctx context.Context, acceptor sessionAcceptor, publisher programPublisher,
	mapping *mapping, logger *slog.Logger) error {
	ctx, cancel := context.WithCancel(ctx)
	accepted := make(chan acceptResult)
	acceptDone := make(chan struct{})
	go func() {
		defer close(acceptDone)
		acceptSessions(ctx, acceptor, accepted)
	}()
	program := &program{publisher: publisher, mapping: mapping, logger: logger}
	err := program.run(ctx, accepted)
	// The accept loop must end before the caller closes the gateway.
	cancel()
	<-acceptDone
	return err
}

// acceptSessions hands every accepted session to the supervisor. It stops
// after the first error and when ctx ends.
func acceptSessions(ctx context.Context, acceptor sessionAcceptor, accepted chan<- acceptResult) {
	for {
		session, err := acceptor.Accept(ctx)
		select {
		case accepted <- acceptResult{session: session, err: err}:
		case <-ctx.Done():
			return
		}
		if err != nil {
			return
		}
	}
}

// program holds the one session that currently feeds the publisher.
type program struct {
	publisher programPublisher
	// mapping is nil without a venue time daemon.
	mapping *mapping
	logger  *slog.Logger
	// current is nil while no source feeds the program.
	current *forwarding
}

// run handles one event at a time, so current needs no lock.
func (p *program) run(ctx context.Context, accepted <-chan acceptResult) error {
	for {
		select {
		case <-ctx.Done():
			p.stopCurrent(reasonShutdown)
			return nil
		case <-p.publisher.Lost():
			p.stopCurrent(reasonShutdown)
			return errLiveKitLost
		case result := <-accepted:
			if err := p.handleAccept(ctx, result); err != nil {
				return err
			}
		case err := <-p.currentDone():
			if err := p.handleForwardEnd(ctx, err); err != nil {
				return err
			}
		}
	}
}

// currentDone returns the result channel of the current forwarding. A nil
// channel never yields, which suits the time without a source.
func (p *program) currentDone() <-chan error {
	if p.current == nil {
		return nil
	}
	return p.current.done
}

// handleAccept starts forwarding a new session. The newest source takes
// the program over, so an earlier session ends first.
func (p *program) handleAccept(ctx context.Context, result acceptResult) error {
	if result.err != nil {
		p.stopCurrent(reasonShutdown)
		if ctx.Err() != nil {
			return nil
		}
		return fmt.Errorf("accept source session: %w", result.err)
	}
	p.stopCurrent(reasonReplaced)
	forwardCtx, cancel := context.WithCancel(ctx)
	started := &forwarding{session: result.session, cancel: cancel, done: make(chan error, 1)}
	reader := p.startReader(started.session)
	go func() { started.done <- publish.Forward(forwardCtx, reader, p.publisher) }()
	p.current = started
	p.logger.Info("source connected",
		"source", started.session.SourceFingerprint().Hex(),
		"remote", started.session.RemoteAddr().String(),
	)
	return nil
}

// startReader returns the reader of a new session and announces the
// source to the mapping.
func (p *program) startReader(session *ingest.Session) publish.RTPReader {
	if p.mapping == nil {
		return session
	}
	p.mapping.startSource()
	return mappedReader{session: session, mapping: p.mapping}
}

// handleForwardEnd runs when the current forwarding stopped by itself. A
// nil result means the session ended. An error while ctx still runs is a
// failed write to the publisher, because the supervisor did not cancel
// this forwarding.
func (p *program) handleForwardEnd(ctx context.Context, err error) error {
	ended := p.current
	p.current = nil
	ended.cancel()
	if err == nil {
		reason := reasonClosed
		if ended.session.EndedIdle() {
			reason = reasonIdle
		}
		p.finish(ended.session, reason)
		return nil
	}
	// The session ends either way. A close error is not actionable.
	_ = ended.session.Close()
	p.finish(ended.session, reasonShutdown)
	if ctx.Err() != nil {
		// The process is stopping, and the forwarding noticed first. The
		// loop returns on its next turn.
		return nil
	}
	return fmt.Errorf("forward program to LiveKit: %w", err)
}

// stopCurrent ends the current forwarding, closes its session to free the
// source slot, and waits for its goroutine.
func (p *program) stopCurrent(reason string) {
	stopped := p.current
	if stopped == nil {
		return
	}
	p.current = nil
	stopped.cancel()
	// The session ends either way. A close error is not actionable.
	_ = stopped.session.Close()
	<-stopped.done
	p.finish(stopped.session, reason)
}

// finish logs the end of a session and tells the mapping. The forwarding
// of the session has stopped by then.
func (p *program) finish(session *ingest.Session, reason string) {
	if p.mapping != nil {
		p.mapping.endSource()
	}
	p.logger.Info("source session ended",
		"reason", reason,
		"source", session.SourceFingerprint().Hex(),
		"dropped_packets", session.DroppedPackets(),
	)
}
