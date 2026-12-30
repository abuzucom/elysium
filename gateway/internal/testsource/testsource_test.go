package testsource

import (
	"context"
	"encoding/binary"
	"errors"
	"sync"
	"testing"
	"time"

	"github.com/pion/rtp"

	"github.com/abuzucom/elysium/gateway/internal/rtptime"
)

const testSSRC = 0x5eed1234

// recordingWriter keeps every packet and the time it arrived.
type recordingWriter struct {
	mu      sync.Mutex
	packets []*rtp.Packet
	times   []time.Time
	// failAt makes the write of this packet index fail. Negative never
	// fails.
	failAt int
	// onWrite runs after each recorded packet.
	onWrite func(count int)
}

var errWrite = errors.New("socket closed")

func (w *recordingWriter) WriteRTP(packet *rtp.Packet) error {
	w.mu.Lock()
	if len(w.packets) == w.failAt {
		w.mu.Unlock()
		return errWrite
	}
	w.packets = append(w.packets, packet.Clone())
	w.times = append(w.times, time.Now())
	count := len(w.packets)
	onWrite := w.onWrite
	w.mu.Unlock()
	if onWrite != nil {
		onWrite(count)
	}
	return nil
}

func (w *recordingWriter) recorded() []*rtp.Packet {
	w.mu.Lock()
	defer w.mu.Unlock()
	return append([]*rtp.Packet(nil), w.packets...)
}

func newWriter() *recordingWriter { return &recordingWriter{failAt: -1} }

func validConfig(packets int) Config {
	return Config{Packets: packets, PayloadBytes: DefaultPayloadBytes, SSRC: testSSRC}
}

func TestBuildPayloadIsDeterministicAndIndexed(t *testing.T) {
	for _, size := range []int{MinPayloadBytes, 5, DefaultPayloadBytes, 1200} {
		first := BuildPayload(7, size)
		if len(first) != size {
			t.Fatalf("payload holds %d bytes, want %d", len(first), size)
		}
		if got := binary.BigEndian.Uint32(first); got != 7 {
			t.Fatalf("payload index %d, want 7", got)
		}
		if string(first) != string(BuildPayload(7, size)) {
			t.Fatalf("two payloads of index 7 and size %d differ", size)
		}
		if size > MinPayloadBytes && string(first[MinPayloadBytes:]) == string(BuildPayload(8, size)[MinPayloadBytes:]) {
			t.Fatalf("payload body of size %d does not change with the index", size)
		}
	}
}

func TestSendWritesPacedProgram(t *testing.T) {
	const packets = 20
	writer := newWriter()
	started := time.Now()
	sent, err := Send(context.Background(), writer, nil, validConfig(packets))
	elapsed := time.Since(started)
	if err != nil || sent != packets {
		t.Fatalf("Send() = %d, %v; want %d and nil", sent, err, packets)
	}
	got := writer.recorded()
	if len(got) != packets {
		t.Fatalf("writer recorded %d packets, want %d", len(got), packets)
	}
	for i, packet := range got {
		header := packet.Header
		if header.Version != 2 || header.PayloadType != PayloadType || header.SSRC != testSSRC {
			t.Fatalf("packet %d header = %+v, want version 2, payload type %d, SSRC %#x", i, header, PayloadType, testSSRC)
		}
		if int(header.SequenceNumber) != i || header.Timestamp != uint32(i*FrameSamples) {
			t.Fatalf("packet %d has sequence %d and timestamp %d, want %d and %d",
				i, header.SequenceNumber, header.Timestamp, i, i*FrameSamples)
		}
		if header.Extension {
			t.Fatalf("packet %d carries a header extension, want none without an ACT extension ID", i)
		}
		if string(packet.Payload) != string(BuildPayload(i, DefaultPayloadBytes)) {
			t.Fatalf("packet %d payload differs from BuildPayload", i)
		}
	}
	// The first packet leaves at once. The last leaves 19 frames later.
	nominal := time.Duration(packets-1) * FrameDuration
	if elapsed < nominal*9/10 {
		t.Fatalf("Send() took %v, want at least about %v: one packet per %v", elapsed, nominal, FrameDuration)
	}
	if elapsed > nominal+2*time.Second {
		t.Fatalf("Send() took %v, far beyond the nominal %v", elapsed, nominal)
	}
}

func TestSendAttachesCaptureTime(t *testing.T) {
	const actID = 5
	captured := time.Date(2026, 12, 25, 12, 0, 0, 250_000_000, time.UTC)
	calls := 0
	cfg := validConfig(3)
	cfg.ACTExtensionID = actID
	cfg.Now = func() time.Time {
		calls++
		return captured.Add(time.Duration(calls-1) * FrameDuration)
	}
	writer := newWriter()
	if _, err := Send(context.Background(), writer, nil, cfg); err != nil {
		t.Fatalf("Send() error = %v", err)
	}
	if got := len(writer.recorded()); got != 3 {
		t.Fatalf("writer recorded %d packets, want 3", got)
	}
	for i, packet := range writer.recorded() {
		raw := packet.GetExtension(actID)
		var act rtptime.AbsCaptureTime
		if err := act.UnmarshalBinary(raw); err != nil {
			t.Fatalf("packet %d abs-capture-time %x: %v", i, raw, err)
		}
		want := rtptime.EncodeNTPTime(captured.Add(time.Duration(i) * FrameDuration))
		if act.CaptureTimestamp != want {
			t.Fatalf("packet %d capture timestamp %#x, want %#x", i, act.CaptureTimestamp, want)
		}
		if act.HasEstimatedCaptureClockOffset {
			t.Fatalf("packet %d carries a clock offset, want none from a test source", i)
		}
	}
}

func TestSendStopsCleanlyOnCancel(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	writer := newWriter()
	writer.onWrite = func(count int) {
		if count == 3 {
			cancel()
		}
	}
	// Zero packets means the program runs until the context ends.
	sent, err := Send(ctx, writer, nil, validConfig(0))
	if err != nil {
		t.Fatalf("Send() error = %v after cancellation, want nil", err)
	}
	if sent != 3 {
		t.Fatalf("Send() sent %d packets, want the 3 written before cancellation", sent)
	}
}

func TestSendReportsEndedSession(t *testing.T) {
	ended := make(chan struct{})
	writer := newWriter()
	writer.onWrite = func(count int) {
		if count == 2 {
			close(ended)
		}
	}
	sent, err := Send(context.Background(), writer, ended, validConfig(0))
	if !errors.Is(err, ErrSessionEnded) {
		t.Fatalf("Send() error = %v, want %v", err, ErrSessionEnded)
	}
	if sent != 2 {
		t.Fatalf("Send() sent %d packets, want the 2 written before the session ended", sent)
	}
}

func TestSendReturnsWriteError(t *testing.T) {
	writer := newWriter()
	writer.failAt = 2
	sent, err := Send(context.Background(), writer, nil, validConfig(10))
	if !errors.Is(err, errWrite) {
		t.Fatalf("Send() error = %v, want the write error", err)
	}
	if sent != 2 {
		t.Fatalf("Send() sent %d packets, want the 2 written before the failure", sent)
	}
}

func TestSendRejectsInvalidConfig(t *testing.T) {
	cases := map[string]func(*Config){
		"negative packet count":         func(c *Config) { c.Packets = -1 },
		"payload below the index size":  func(c *Config) { c.PayloadBytes = MinPayloadBytes - 1 },
		"payload beyond one datagram":   func(c *Config) { c.PayloadBytes = MaxPayloadBytes + 1 },
		"reserved ACT extension ID":     func(c *Config) { c.ACTExtensionID = 15; c.Now = time.Now },
		"ACT extension without a clock": func(c *Config) { c.ACTExtensionID = 5 },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			cfg := validConfig(1)
			mutate(&cfg)
			writer := newWriter()
			sent, err := Send(context.Background(), writer, nil, cfg)
			if !errors.Is(err, ErrInvalidConfig) {
				t.Fatalf("Send() error = %v, want %v", err, ErrInvalidConfig)
			}
			if sent != 0 || len(writer.recorded()) != 0 {
				t.Fatalf("Send() wrote %d packets with an invalid configuration", len(writer.recorded()))
			}
		})
	}
}

func TestBuildPacketWrapsSequenceAndTimestamp(t *testing.T) {
	cfg := validConfig(0)
	packet, err := BuildPacket(cfg, 65536+3, time.Time{})
	if err != nil {
		t.Fatalf("BuildPacket() error = %v", err)
	}
	if packet.Header.SequenceNumber != 3 {
		t.Fatalf("sequence number %d after the 16-bit wrap, want 3", packet.Header.SequenceNumber)
	}
	// 2^32 / 480 frames fill the 32-bit timestamp. The next frame
	// starts 224 samples into the new cycle.
	index := (1<<32)/FrameSamples + 1
	wrapped, err := BuildPacket(cfg, index, time.Time{})
	if err != nil {
		t.Fatalf("BuildPacket() error = %v", err)
	}
	const want = 224
	if wrapped.Header.Timestamp != want {
		t.Fatalf("timestamp %d after the 32-bit wrap, want %d", wrapped.Header.Timestamp, want)
	}
}
