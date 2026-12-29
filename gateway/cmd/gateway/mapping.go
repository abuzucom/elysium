package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/pion/rtp"

	"github.com/abuzucom/elysium/common/rawclock"
	"github.com/abuzucom/elysium/common/venueclient"
	"github.com/abuzucom/elysium/gateway/internal/capturemap"
	"github.com/abuzucom/elysium/gateway/internal/ingest"
	"github.com/abuzucom/elysium/gateway/internal/rtptime"
)

// Mapping limits (docs/decisions.md, docs/backlog.md). All are
// experimental. The first four are flag defaults.
const (
	defaultMappingJumpLimit  = 20 * time.Millisecond
	defaultMappingDelayBound = 20 * time.Millisecond
	defaultMappingWindow     = 10 * time.Second
	defaultMappingHoldover   = 60 * time.Second

	mappingSampleRateHz   = 48000
	mappingWarmUp         = time.Second
	mappingReorderWindow  = 100 * time.Millisecond
	mappingMaxForwardJump = time.Second
	mappingSourceDriftPPM = 100
	// mappingMaxUncertainty is the unreliable level of D-021.
	mappingMaxUncertainty = 100 * time.Millisecond
	// mappingRepeatInterval is the time between repeated messages.
	mappingRepeatInterval = time.Second
	// mappingQueueMessages bounds the messages that wait for a slow data
	// channel. The next repetition covers a dropped one.
	mappingQueueMessages = 32
)

// dataSender sends one reliable message to every participant.
// *publish.Publisher implements it.
type dataSender interface {
	SendData(topic string, payload []byte) error
}

// mappingConfig returns the mapper limits of the configuration.
func mappingConfig(cfg config) capturemap.Config {
	return capturemap.Config{
		SampleRateHz:   mappingSampleRateHz,
		ReorderWindow:  mappingReorderWindow,
		MaxForwardJump: mappingMaxForwardJump,
		JumpLimit:      cfg.mappingJumpLimit,
		DelayBound:     cfg.mappingDelayBound,
		Window:         cfg.mappingWindow,
		WarmUp:         mappingWarmUp,
		Holdover:       cfg.mappingHoldover,
		MaxUncertainty: mappingMaxUncertainty,
		SourceDriftPPM: mappingSourceDriftPPM,
	}
}

// validateMappingFlags checks that the venue time flags fit together and
// that the limits are usable.
func validateMappingFlags(cfg config) error {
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
	if _, err := capturemap.New(mappingConfig(cfg)); err != nil {
		return fmt.Errorf("-mapping flags: %w", err)
	}
	return nil
}

// venueTime is the venue time client with the clock it shares with the
// ingest path. Both fields are nil without a venue time daemon.
type venueTime struct {
	client    *venueclient.Client
	monotonic func() time.Duration
}

// newVenueTime builds the client of the venue time daemon when the
// configuration names one. It contacts no daemon yet.
func newVenueTime(cfg config, logger *slog.Logger) (venueTime, error) {
	if cfg.venueTimeAddr == "" {
		return venueTime{}, nil
	}
	monotonic, err := rawclock.New()
	if err != nil {
		return venueTime{}, err
	}
	tlsConfig, err := venueclient.LoadTLS(cfg.venueTimeFiles)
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
	return venueTime{client: client, monotonic: monotonic}, nil
}

// newMapping returns the mapping that reports through publisher, or nil
// without a venue time daemon.
func (v venueTime) newMapping(cfg config, publisher programPublisher, logger *slog.Logger) (*mapping, error) {
	if v.client == nil {
		return nil, nil
	}
	sender, ok := publisher.(dataSender)
	if !ok {
		return nil, errors.New("the publisher cannot send quality messages")
	}
	mapper, err := capturemap.New(mappingConfig(cfg))
	if err != nil {
		return nil, err
	}
	return newMapping(mapper, venueReader(v.client), v.monotonic, uint8(cfg.sourceACTExtensionID), sender, logger), nil
}

// start runs the client and the messages in the background. The returned
// function stops both and waits for their end.
func (v venueTime) start(ctx context.Context, m *mapping) (stop func()) {
	if m == nil {
		return func() {}
	}
	ctx, cancel := context.WithCancel(ctx)
	var running sync.WaitGroup
	running.Go(func() { v.client.Run(ctx) })
	running.Go(func() { m.run(ctx) })
	return func() {
		cancel()
		running.Wait()
	}
}

// venueReader adapts the client to the mapper.
func venueReader(client *venueclient.Client) func(at time.Duration) capturemap.Venue {
	return func(at time.Duration) capturemap.Venue {
		estimate := client.At(at)
		return capturemap.Venue{
			Valid:       estimate.State != venueclient.StateUnsynchronized,
			Holdover:    estimate.State == venueclient.StateHoldover,
			UTC:         estimate.UTC,
			At:          at,
			Uncertainty: estimate.Uncertainty,
			Epoch:       estimate.Epoch,
			Timeline:    estimate.Timeline,
		}
	}
}

// mapping maps the capture time of program packets and tells listeners
// about the quality (docs/contracts/mapping-quality-v0.md).
//
// Packets never wait for messages. One goroutine sends them from a
// bounded queue.
type mapping struct {
	mapper    *capturemap.Mapper
	venue     func(at time.Duration) capturemap.Venue
	monotonic func() time.Duration
	// extensionID is the abs-capture-time ID of the source. Zero means
	// that sources send none.
	extensionID uint8
	sender      dataSender
	logger      *slog.Logger

	// mu keeps the queue in the order of the statuses.
	mu     sync.Mutex
	last   capturemap.Status
	queued bool
	queue  chan capturemap.Status
}

func newMapping(mapper *capturemap.Mapper, venue func(time.Duration) capturemap.Venue, monotonic func() time.Duration,
	extensionID uint8, sender dataSender, logger *slog.Logger) *mapping {
	return &mapping{
		mapper:      mapper,
		venue:       venue,
		monotonic:   monotonic,
		extensionID: extensionID,
		sender:      sender,
		logger:      logger,
		queue:       make(chan capturemap.Status, mappingQueueMessages),
	}
}

func (m *mapping) startSource() { m.mapper.StartSource() }

// endSource reports at once that no source feeds the program.
func (m *mapping) endSource() {
	m.mapper.EndSource()
	m.announce(false)
}

// announce queues the current status. Without repeat it queues only a
// change.
func (m *mapping) announce(repeat bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	now := m.monotonic()
	m.queueLocked(m.mapper.Status(now, m.venue(now)), repeat)
}

func (m *mapping) queueLocked(status capturemap.Status, repeat bool) {
	changed := !m.queued || !status.SameRun(m.last)
	m.last, m.queued = status, true
	if !changed && !repeat {
		return
	}
	if changed {
		m.logger.Info("capture mapping changed",
			"state", string(status.State),
			"reason", string(status.Reason),
			"uncertainty", status.Uncertainty,
			"stream_epoch", status.StreamEpoch,
			"venue_epoch", status.VenueEpoch,
			"timeline", status.Timeline,
		)
	}
	select {
	case m.queue <- status:
	default:
	}
}

// annotate maps one packet and rewrites its abs-capture-time extension.
func (m *mapping) annotate(packet ingest.Packet) error {
	capture, hasCapture := m.captureOf(packet.RTP)
	m.mu.Lock()
	result := m.mapper.Observe(capturemap.Packet{
		Arrival:    packet.Arrival,
		SSRC:       packet.RTP.SSRC,
		RTP:        packet.RTP.Timestamp,
		Capture:    capture,
		HasCapture: hasCapture,
	}, m.venue(packet.Arrival))
	m.queueLocked(result.Status, false)
	m.mu.Unlock()
	if !hasCapture {
		return nil
	}
	payload, err := rtptime.AbsCaptureTime{
		CaptureTimestamp:               capture,
		EstimatedCaptureClockOffset:    result.Offset,
		HasEstimatedCaptureClockOffset: result.HasOffset,
	}.MarshalBinary()
	if err != nil {
		return fmt.Errorf("encode abs-capture-time: %w", err)
	}
	if err := packet.RTP.SetExtension(m.extensionID, payload); err != nil {
		return fmt.Errorf("write abs-capture-time: %w", err)
	}
	return nil
}

// captureOf returns the capture time of a packet. It removes an
// extension that does not decode, so no listener sees it.
func (m *mapping) captureOf(packet *rtp.Packet) (uint64, bool) {
	if m.extensionID == 0 {
		return 0, false
	}
	raw := packet.GetExtension(m.extensionID)
	if raw == nil {
		return 0, false
	}
	var act rtptime.AbsCaptureTime
	if err := act.UnmarshalBinary(raw); err != nil {
		// The only failure is a missing extension, which is the goal.
		_ = packet.DelExtension(m.extensionID)
		return 0, false
	}
	return act.CaptureTimestamp, true
}

// run sends queued messages and repeats the status until ctx ends.
func (m *mapping) run(ctx context.Context) {
	repeat := time.NewTicker(mappingRepeatInterval)
	defer repeat.Stop()
	m.announce(false)
	var sequence uint64
	failing := false
	for {
		select {
		case <-ctx.Done():
			return
		case <-repeat.C:
			m.announce(true)
		case status := <-m.queue:
			sequence++
			err := m.send(sequence, status)
			if err != nil && !failing {
				m.logger.Warn("quality message failed", "error", err)
			}
			failing = err != nil
		}
	}
}

func (m *mapping) send(sequence uint64, status capturemap.Status) error {
	payload, err := capturemap.EncodeMessage(sequence, status)
	if err != nil {
		return err
	}
	return m.sender.SendData(capturemap.MessageTopic, payload)
}

// mappedReader yields the packets of one session with mapped capture
// time.
type mappedReader struct {
	session *ingest.Session
	mapping *mapping
}

func (r mappedReader) ReadRTP(ctx context.Context) (*rtp.Packet, error) {
	packet, err := r.session.ReadPacket(ctx)
	if err != nil {
		return nil, err
	}
	if err := r.mapping.annotate(packet); err != nil {
		return nil, err
	}
	return packet.RTP, nil
}
