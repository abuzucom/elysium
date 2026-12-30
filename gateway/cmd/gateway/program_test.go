package main

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"errors"
	"fmt"
	"log/slog"
	"math/big"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/pion/rtp"

	"github.com/abuzucom/elysium/gateway/internal/ingest"
)

// Test-only limits. They are not approved production values.
const (
	testHandshakeTimeout = 5 * time.Second
	testWait             = 5 * time.Second
	testQuietWait        = 300 * time.Millisecond
	testIdleTimeout      = 200 * time.Millisecond
	testQueuePackets     = 64
	testOpusPayloadType  = 111
	testFrameSamples     = 480
)

// syncBuffer is a log sink that is safe for concurrent writes.
type syncBuffer struct {
	mu     sync.Mutex
	buffer bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buffer.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buffer.String()
}

// waitFor polls until condition holds.
func waitFor(t *testing.T, what string, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(testWait)
	for !condition() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out after %v waiting for %s", testWait, what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// recordingPublisher stands in for the LiveKit side of the program.
type recordingPublisher struct {
	mu       sync.Mutex
	payloads []string
	writeErr error
	closed   bool

	lost     chan struct{}
	lostOnce sync.Once
}

func newRecordingPublisher() *recordingPublisher {
	return &recordingPublisher{lost: make(chan struct{})}
}

func (p *recordingPublisher) WriteRTP(packet *rtp.Packet) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.writeErr != nil {
		return p.writeErr
	}
	p.payloads = append(p.payloads, string(packet.Payload))
	return nil
}

func (p *recordingPublisher) Lost() <-chan struct{} { return p.lost }

// lose reports a lost LiveKit connection.
func (p *recordingPublisher) lose() {
	p.lostOnce.Do(func() { close(p.lost) })
}

func (p *recordingPublisher) Close() {
	p.mu.Lock()
	p.closed = true
	p.mu.Unlock()
	p.lose()
}

func (p *recordingPublisher) isClosed() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.closed
}

func (p *recordingPublisher) failWrites(err error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.writeErr = err
}

func (p *recordingPublisher) recorded() []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	return append([]string(nil), p.payloads...)
}

func (p *recordingPublisher) has(payload string) bool {
	for _, got := range p.recorded() {
		if got == payload {
			return true
		}
	}
	return false
}

// newCertificate creates a self-signed ECDSA P-256 certificate for tests.
func newCertificate(t *testing.T, name string) tls.Certificate {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("GenerateKey() error = %v", err)
	}
	template := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: name},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(time.Hour),
	}
	der, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		t.Fatalf("CreateCertificate() error = %v", err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}

func fingerprintOf(cert tls.Certificate) ingest.Fingerprint {
	return ingest.FingerprintSHA256(cert.Certificate[0])
}

// programFixture runs forwardProgram against a real ingest gateway and a
// recording publisher.
type programFixture struct {
	gateway     *ingest.Gateway
	gatewayCert tls.Certificate
	publisher   *recordingPublisher
	logs        *syncBuffer
	cancel      context.CancelFunc
	done        chan error
	// sources holds one certificate per pinned source name.
	sources map[string]tls.Certificate
}

// startProgram starts a gateway that pins the named sources, and the
// program supervisor on top of it.
func startProgram(t *testing.T, maxSources int, idle time.Duration, sourceNames ...string) *programFixture {
	t.Helper()
	f := &programFixture{
		gatewayCert: newCertificate(t, "gateway"),
		publisher:   newRecordingPublisher(),
		logs:        &syncBuffer{},
		done:        make(chan error, 1),
		sources:     make(map[string]tls.Certificate),
	}
	allowed := make([]ingest.Fingerprint, 0, len(sourceNames))
	for _, name := range sourceNames {
		f.sources[name] = newCertificate(t, name)
		allowed = append(allowed, fingerprintOf(f.sources[name]))
	}
	gateway, err := ingest.Listen(&net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)}, ingest.GatewayConfig{
		Certificate:      f.gatewayCert,
		AllowedSources:   allowed,
		HandshakeTimeout: testHandshakeTimeout,
		MaxSources:       maxSources,
		QueuePackets:     testQueuePackets,
		IdleTimeout:      idle,
	})
	if err != nil {
		t.Fatalf("ingest.Listen() error = %v", err)
	}
	f.gateway = gateway
	ctx, cancel := context.WithCancel(context.Background())
	f.cancel = cancel
	logger := slog.New(slog.NewTextHandler(f.logs, nil))
	go func() { f.done <- forwardProgram(ctx, gateway, f.publisher, logger) }()
	t.Cleanup(func() {
		cancel()
		if err := gateway.Close(); err != nil {
			t.Errorf("Gateway.Close() error = %v", err)
		}
	})
	return f
}

// dial connects the named source and waits until the supervisor
// forwards its session.
func (f *programFixture) dial(t *testing.T, name string) *ingest.Source {
	t.Helper()
	return dialAndAwaitConnect(t, f.logs, f.gateway.Addr(), f.sources[name], f.gatewayCert)
}

// connectLine is the log line the supervisor writes once it forwards a
// new session.
const connectLine = "source connected"

// dialAndAwaitConnect connects a source and waits for the next connect
// line. A source finishes its handshake a moment before the gateway
// registers the session, and the gateway drops RTP that arrives in
// between. A test that sends at once would lose its first packet.
func dialAndAwaitConnect(t *testing.T, logs *syncBuffer, addr *net.UDPAddr, sourceCert, gatewayCert tls.Certificate) *ingest.Source {
	t.Helper()
	before := strings.Count(logs.String(), connectLine)
	source := dialSource(t, addr, sourceCert, gatewayCert)
	waitFor(t, "the connect line of the new source", func() bool {
		return strings.Count(logs.String(), connectLine) > before
	})
	return source
}

func dialSource(t *testing.T, addr *net.UDPAddr, sourceCert, gatewayCert tls.Certificate) *ingest.Source {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), testHandshakeTimeout)
	defer cancel()
	source, err := ingest.DialSource(ctx, addr, ingest.SourceConfig{
		Certificate:        sourceCert,
		GatewayFingerprint: fingerprintOf(gatewayCert),
	})
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	t.Cleanup(func() { _ = source.Close() })
	return source
}

// send writes one packet with the given payload. A source whose session
// the gateway closed may refuse the write, so the error is returned.
func send(source *ingest.Source, sequence int, payload string) error {
	return source.WriteRTP(&rtp.Packet{
		Header: rtp.Header{
			Version:        2,
			PayloadType:    testOpusPayloadType,
			SequenceNumber: uint16(sequence),
			Timestamp:      uint32(sequence * testFrameSamples),
			SSRC:           0x5eed1234,
		},
		Payload: []byte(payload),
	})
}

// mustSend writes numbered packets and waits until the publisher has
// recorded each of them.
func (f *programFixture) mustSend(t *testing.T, source *ingest.Source, label string, count int) {
	t.Helper()
	for i := range count {
		payload := fmt.Sprintf("%s-%d", label, i)
		if err := send(source, i, payload); err != nil {
			t.Fatalf("WriteRTP(%s) error = %v", payload, err)
		}
		waitFor(t, "the publisher to record "+payload, func() bool { return f.publisher.has(payload) })
	}
}

// wait returns the supervisor result.
func (f *programFixture) wait(t *testing.T) error {
	t.Helper()
	select {
	case err := <-f.done:
		return err
	case <-time.After(testWait):
		t.Fatalf("forwardProgram did not return within %v; logs:\n%s", testWait, f.logs.String())
		return nil
	}
}

// wantRunning fails when the supervisor returns within testQuietWait.
func (f *programFixture) wantRunning(t *testing.T) {
	t.Helper()
	select {
	case err := <-f.done:
		t.Fatalf("forwardProgram returned %v, want it to keep running", err)
	case <-time.After(testQuietWait):
	}
}

func TestProgramForwardsSourcePacketsInOrder(t *testing.T) {
	f := startProgram(t, 2, 0, "dj-computer")
	source := f.dial(t, "dj-computer")
	f.mustSend(t, source, "a", 5)
	want := []string{"a-0", "a-1", "a-2", "a-3", "a-4"}
	if got := f.publisher.recorded(); strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("publisher recorded %v, want %v", got, want)
	}
	if !strings.Contains(f.logs.String(), connectLine) {
		t.Fatalf("no connect line logged:\n%s", f.logs.String())
	}
}

func TestNewestSourceTakesOverProgram(t *testing.T) {
	// Two slots. The third source fits only when the takeover freed the
	// slot of the first.
	f := startProgram(t, 2, 0, "first", "second", "third")
	first := f.dial(t, "first")
	f.mustSend(t, first, "first", 3)

	second := f.dial(t, "second")
	f.mustSend(t, second, "second", 3)
	waitFor(t, "the takeover log line", func() bool {
		return strings.Contains(f.logs.String(), "reason=replaced")
	})

	// The first source may not have noticed the close. Its packets must
	// not reach the program again.
	for i := range 5 {
		_ = send(first, 100+i, fmt.Sprintf("stale-%d", i))
	}
	time.Sleep(testQuietWait)
	for _, payload := range f.publisher.recorded() {
		if strings.HasPrefix(payload, "stale-") {
			t.Fatalf("publisher recorded %q from the replaced source", payload)
		}
	}

	third := f.dial(t, "third")
	f.mustSend(t, third, "third", 3)
	if got := strings.Count(f.logs.String(), "reason=replaced"); got != 2 {
		t.Fatalf("%d takeover lines logged, want 2:\n%s", got, f.logs.String())
	}
	f.wantRunning(t)
}

func TestIdleSourceLeavesProgramToNextSource(t *testing.T) {
	// One slot. The second source fits only after the idle close.
	f := startProgram(t, 1, testIdleTimeout, "first", "second")
	first := f.dial(t, "first")
	f.mustSend(t, first, "first", 2)
	waitFor(t, "the idle log line", func() bool {
		return strings.Contains(f.logs.String(), "reason=idle")
	})
	f.wantRunning(t)

	second := f.dial(t, "second")
	// Keep the second session alive while its packets are checked.
	f.mustSend(t, second, "second", 2)
}

func TestCleanSourceCloseKeepsProgramRunning(t *testing.T) {
	f := startProgram(t, 1, 0, "first", "second")
	first := f.dial(t, "first")
	f.mustSend(t, first, "first", 2)
	if err := first.Close(); err != nil {
		t.Fatalf("Source.Close() error = %v", err)
	}
	waitFor(t, "the close log line", func() bool {
		return strings.Contains(f.logs.String(), "reason=closed")
	})
	f.wantRunning(t)

	second := f.dial(t, "second")
	f.mustSend(t, second, "second", 2)
}

var errTrackWrite = errors.New("track write failed")

func TestProgramStopsWhenPublisherWriteFails(t *testing.T) {
	f := startProgram(t, 2, 0, "dj-computer")
	source := f.dial(t, "dj-computer")
	f.mustSend(t, source, "a", 1)
	f.publisher.failWrites(errTrackWrite)
	if err := send(source, 1, "a-1"); err != nil {
		t.Fatalf("WriteRTP() error = %v", err)
	}
	err := f.wait(t)
	if !errors.Is(err, errTrackWrite) {
		t.Fatalf("forwardProgram error = %v, want the publisher write error", err)
	}
}

func TestProgramStopsWhenLiveKitIsLost(t *testing.T) {
	t.Run("without a source", func(t *testing.T) {
		f := startProgram(t, 2, 0, "dj-computer")
		f.wantRunning(t)
		f.publisher.lose()
		if err := f.wait(t); !errors.Is(err, errLiveKitLost) {
			t.Fatalf("forwardProgram error = %v, want %v", err, errLiveKitLost)
		}
	})
	t.Run("while a source sends", func(t *testing.T) {
		// One slot. The next source fits only when the supervisor closed
		// the session on its way out.
		f := startProgram(t, 1, 0, "first", "second")
		first := f.dial(t, "first")
		f.mustSend(t, first, "first", 2)
		f.publisher.lose()
		if err := f.wait(t); !errors.Is(err, errLiveKitLost) {
			t.Fatalf("forwardProgram error = %v, want %v", err, errLiveKitLost)
		}
		dialSource(t, f.gateway.Addr(), f.sources["second"], f.gatewayCert)
	})
}

func TestProgramStopsCleanlyOnCancel(t *testing.T) {
	// One slot. The next source fits only when the supervisor closed the
	// session on its way out.
	f := startProgram(t, 1, 0, "first", "second")
	first := f.dial(t, "first")
	f.mustSend(t, first, "first", 2)
	f.cancel()
	if err := f.wait(t); err != nil {
		t.Fatalf("forwardProgram error = %v after cancellation, want nil", err)
	}
	if !strings.Contains(f.logs.String(), "reason=shutdown") {
		t.Fatalf("no shutdown line logged:\n%s", f.logs.String())
	}
	dialSource(t, f.gateway.Addr(), f.sources["second"], f.gatewayCert)
}

func TestProgramStopsWhenGatewayCloses(t *testing.T) {
	f := startProgram(t, 2, 0, "dj-computer")
	f.wantRunning(t)
	if err := f.gateway.Close(); err != nil {
		t.Fatalf("Gateway.Close() error = %v", err)
	}
	if err := f.wait(t); !errors.Is(err, ingest.ErrClosed) {
		t.Fatalf("forwardProgram error = %v, want %v", err, ingest.ErrClosed)
	}
}

func TestProgramLogHoldsNoPayload(t *testing.T) {
	f := startProgram(t, 2, 0, "dj-computer")
	source := f.dial(t, "dj-computer")
	f.mustSend(t, source, "confidential-audio", 3)
	f.cancel()
	if err := f.wait(t); err != nil {
		t.Fatalf("forwardProgram error = %v", err)
	}
	if strings.Contains(f.logs.String(), "confidential-audio") {
		t.Fatalf("log holds packet payload:\n%s", f.logs.String())
	}
}
