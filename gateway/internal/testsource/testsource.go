// Package testsource generates a paced synthetic program for tests and
// manual checks of the ingest path.
//
// The payloads are numbered filler bytes, not encoded Opus. A real
// listener cannot decode them. A DJ-computer source with an approved Opus
// encoder replaces this package later (docs/backlog.md).
package testsource

import (
	"context"
	"encoding/binary"
	"errors"
	"fmt"
	"time"

	"github.com/pion/rtp"

	"github.com/abuzucom/elysium/gateway/internal/rtptime"
)

// Program format, matching the approved stream: 48 kHz, 10 ms frames.
const (
	FrameDuration = 10 * time.Millisecond
	FrameSamples  = 480
	// PayloadType is the dynamic RTP payload type the tests use for Opus.
	PayloadType = 111
	// MinPayloadBytes holds the packet index every payload starts with.
	MinPayloadBytes = 4
	// MaxPayloadBytes keeps one packet inside a common network MTU.
	MaxPayloadBytes = 1200
	// DefaultPayloadBytes approximates one 10 ms frame at 256 kbps.
	DefaultPayloadBytes = 320
)

const (
	rtpVersion = 2
	// maxOneByteExtensionID is the largest one-byte RTP header extension
	// ID. ID 15 is reserved (RFC 8285 section 4.2).
	maxOneByteExtensionID = 14
	// fillerStep spreads the filler bytes, so payloads of neighboring
	// packets differ beyond the index.
	fillerStep = 31
)

// ErrSessionEnded reports that the gateway ended the source session, for
// example after a newer source took the program over.
var ErrSessionEnded = errors.New("testsource: the gateway ended the session")

// ErrInvalidConfig reports an unusable program configuration.
var ErrInvalidConfig = errors.New("testsource: invalid configuration")

// Writer accepts RTP packets. An ingest source satisfies it.
type Writer interface {
	WriteRTP(packet *rtp.Packet) error
}

// Config describes one synthetic program.
type Config struct {
	// Packets ends the program after this many packets. Zero sends until
	// the context ends.
	Packets int
	// PayloadBytes is the size of each payload, from MinPayloadBytes to
	// MaxPayloadBytes.
	PayloadBytes int
	// ACTExtensionID is the one-byte header extension ID for
	// abs-capture-time. Zero sends none.
	ACTExtensionID uint8
	SSRC           uint32
	// Now reads the capture clock for abs-capture-time. It is required
	// when ACTExtensionID is set. A test source has no audio clock, so
	// production callers pass the system clock.
	Now func() time.Time
}

func (cfg Config) validate() error {
	switch {
	case cfg.Packets < 0:
		return fmt.Errorf("%w: packet count must not be negative", ErrInvalidConfig)
	case cfg.PayloadBytes < MinPayloadBytes || cfg.PayloadBytes > MaxPayloadBytes:
		return fmt.Errorf("%w: payload size must be %d to %d bytes", ErrInvalidConfig, MinPayloadBytes, MaxPayloadBytes)
	case cfg.ACTExtensionID > maxOneByteExtensionID:
		return fmt.Errorf("%w: ACT extension ID must be 0 to %d", ErrInvalidConfig, maxOneByteExtensionID)
	case cfg.ACTExtensionID != 0 && cfg.Now == nil:
		return fmt.Errorf("%w: abs-capture-time needs a capture clock", ErrInvalidConfig)
	}
	return nil
}

// BuildPayload returns the payload of one packet: the packet index as 4
// big-endian bytes, then filler bytes that depend on the index. A
// receiver can tell which packet arrived and whether it arrived intact.
// size must be at least MinPayloadBytes.
func BuildPayload(index, size int) []byte {
	payload := make([]byte, size)
	binary.BigEndian.PutUint32(payload, uint32(index))
	for i := MinPayloadBytes; i < size; i++ {
		payload[i] = byte(index*fillerStep + i)
	}
	return payload
}

// BuildPacket returns packet index of the program. The sequence number
// and the timestamp wrap like those of any long RTP stream. captured is
// the capture instant for abs-capture-time and is unused without an ACT
// extension ID.
func BuildPacket(cfg Config, index int, captured time.Time) (*rtp.Packet, error) {
	packet := &rtp.Packet{
		Header: rtp.Header{
			Version:        rtpVersion,
			PayloadType:    PayloadType,
			SequenceNumber: uint16(index),
			Timestamp:      uint32(index) * FrameSamples,
			SSRC:           cfg.SSRC,
		},
		Payload: BuildPayload(index, cfg.PayloadBytes),
	}
	if cfg.ACTExtensionID == 0 {
		return packet, nil
	}
	// A test source has no second clock, so it sends no clock offset.
	act, err := rtptime.AbsCaptureTime{CaptureTimestamp: rtptime.EncodeNTPTime(captured)}.MarshalBinary()
	if err != nil {
		return nil, fmt.Errorf("testsource: encode abs-capture-time: %w", err)
	}
	if err := packet.SetExtension(cfg.ACTExtensionID, act); err != nil {
		return nil, fmt.Errorf("testsource: attach abs-capture-time: %w", err)
	}
	return packet, nil
}

// Send writes one packet per frame duration. It returns how many packets
// it wrote. It ends without an error after cfg.Packets packets and when
// ctx ends. It returns ErrSessionEnded when ended closes, and the write
// error when a write fails. A nil ended channel never closes.
//
// Packet n leaves n frame durations after the first. A late packet does
// not shift the ones after it, so the long-run rate stays exact.
func Send(ctx context.Context, writer Writer, ended <-chan struct{}, cfg Config) (int, error) {
	if err := cfg.validate(); err != nil {
		return 0, err
	}
	started := time.Now()
	timer := time.NewTimer(0)
	defer timer.Stop()
	for index := 0; cfg.Packets == 0 || index < cfg.Packets; index++ {
		select {
		case <-ctx.Done():
			return index, nil
		case <-ended:
			return index, ErrSessionEnded
		case <-timer.C:
		}
		if err := sendPacket(writer, cfg, index); err != nil {
			return index, err
		}
		due := started.Add(time.Duration(index+1) * FrameDuration)
		timer.Reset(time.Until(due))
	}
	return cfg.Packets, nil
}

// sendPacket builds and writes packet index.
func sendPacket(writer Writer, cfg Config, index int) error {
	var captured time.Time
	if cfg.ACTExtensionID != 0 {
		captured = cfg.Now()
	}
	packet, err := BuildPacket(cfg, index, captured)
	if err != nil {
		return err
	}
	if err := writer.WriteRTP(packet); err != nil {
		return fmt.Errorf("testsource: write packet %d: %w", index, err)
	}
	return nil
}
