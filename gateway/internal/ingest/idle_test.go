package ingest

import (
	"context"
	"crypto/tls"
	"errors"
	"net"
	"testing"
	"time"
)

// Test-only idle timing. The margins absorb scheduler delay on a loaded
// CI runner.
const (
	testIdleTimeout = 200 * time.Millisecond
	// testIdleSendGap keeps a session alive: several packets arrive
	// within each idle timeout.
	testIdleSendGap = 40 * time.Millisecond
	// testIdleCloseWait bounds how long a test waits for an idle close.
	testIdleCloseWait = 5 * time.Second
)

// startIdleGateway starts a gateway with the given idle timeout and
// source limit.
func startIdleGateway(t *testing.T, gatewayCert tls.Certificate, idle time.Duration, maxSources int,
	allowed ...Fingerprint) *Gateway {
	t.Helper()
	gateway, err := Listen(loopback, GatewayConfig{
		Certificate:      gatewayCert,
		AllowedSources:   allowed,
		HandshakeTimeout: testHandshakeTimeout,
		MaxSources:       maxSources,
		QueuePackets:     testQueuePackets,
		IdleTimeout:      idle,
	})
	if err != nil {
		t.Fatalf("Listen() error = %v", err)
	}
	t.Cleanup(func() {
		if err := gateway.Close(); err != nil {
			t.Errorf("Gateway.Close() error = %v", err)
		}
	})
	return gateway
}

// idlePair is one authenticated source with its gateway session.
type idlePair struct {
	gateway *Gateway
	source  *Source
	session *Session
}

func startIdlePair(t *testing.T, idle time.Duration, maxSources int) (idlePair, tls.Certificate, tls.Certificate) {
	t.Helper()
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startIdleGateway(t, gatewayCert, idle, maxSources, certificateFingerprint(sourceCert))
	source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	return idlePair{gateway: gateway, source: source, session: acceptSession(t, gateway)}, gatewayCert, sourceCert
}

// waitClosed drains the session until it closes and returns how many
// packets it delivered first.
func waitClosed(t *testing.T, session *Session, wait time.Duration) int {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), wait)
	defer cancel()
	delivered := 0
	for {
		_, err := session.ReadRTP(ctx)
		if errors.Is(err, ErrClosed) {
			return delivered
		}
		if err != nil {
			t.Fatalf("session stayed open for %v: ReadRTP() error = %v", wait, err)
		}
		delivered++
	}
}

// wantOpen fails when the session closes within wait.
func wantOpen(t *testing.T, session *Session, wait time.Duration) {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), wait)
	defer cancel()
	for {
		_, err := session.ReadRTP(ctx)
		if errors.Is(err, context.DeadlineExceeded) {
			return
		}
		if err != nil {
			t.Fatalf("session closed within %v: ReadRTP() error = %v", wait, err)
		}
	}
}

func TestSilentSessionClosesAfterIdleTimeout(t *testing.T) {
	pair, _, _ := startIdlePair(t, testIdleTimeout, testMaxSources)
	started := time.Now()
	if delivered := waitClosed(t, pair.session, testIdleCloseWait); delivered != 0 {
		t.Errorf("silent session delivered %d packets, want none", delivered)
	}
	if elapsed := time.Since(started); elapsed < testIdleTimeout/2 {
		t.Errorf("session closed after %v, want it to stay open for the idle timeout of %v", elapsed, testIdleTimeout)
	}
	if !pair.session.EndedIdle() {
		t.Error("EndedIdle() = false after an idle close, want true")
	}
}

func TestIdleCloseFreesSourceSlot(t *testing.T) {
	// One slot only. A stale session would lock every later source out.
	pair, gatewayCert, sourceCert := startIdlePair(t, testIdleTimeout, 1)
	waitClosed(t, pair.session, testIdleCloseWait)

	// The restarted source arrives from a new port.
	restarted, err := dialTestSource(t, pair.gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() after the idle close error = %v, want the freed slot", err)
	}
	session := acceptSession(t, pair.gateway)
	packets := syntheticPackets(3)
	for _, packet := range packets {
		if err := restarted.WriteRTP(packet); err != nil {
			t.Fatalf("WriteRTP() error = %v", err)
		}
	}
	if got := readPackets(t, session, len(packets)); payloadDigest(got) != payloadDigest(packets) {
		t.Error("the restarted source delivered payloads that differ from the sent payloads")
	}
}

func TestSessionStaysOpenWhileRTPFlows(t *testing.T) {
	pair, _, _ := startIdlePair(t, testIdleTimeout, testMaxSources)
	// Send for several idle timeouts in a row.
	const sendFor = 4 * testIdleTimeout
	packets := syntheticPackets(int(sendFor / testIdleSendGap))
	sent := make(chan error, 1)
	go func() {
		for _, packet := range packets {
			if err := pair.source.WriteRTP(packet); err != nil {
				sent <- err
				return
			}
			time.Sleep(testIdleSendGap)
		}
		sent <- nil
	}()
	received := readPackets(t, pair.session, len(packets))
	if err := <-sent; err != nil {
		t.Fatalf("WriteRTP() error = %v", err)
	}
	if payloadDigest(received) != payloadDigest(packets) {
		t.Error("payloads differ after sending across several idle timeouts")
	}
	if pair.session.EndedIdle() {
		t.Fatal("EndedIdle() = true while RTP was flowing")
	}
	// The source goes silent. The session must then close.
	waitClosed(t, pair.session, testIdleCloseWait)
	if !pair.session.EndedIdle() {
		t.Error("EndedIdle() = false after the source went silent, want true")
	}
}

func TestUnauthenticatedRTPDoesNotKeepSessionAlive(t *testing.T) {
	pair, _, _ := startIdlePair(t, testIdleTimeout, testMaxSources)
	// Plain RTP from the source's own address fails SRTP authentication.
	// It must not count as activity, or anyone who can spoof the address
	// could hold the slot.
	plain, err := syntheticPackets(1)[0].Marshal()
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}
	stop := make(chan struct{})
	flooded := make(chan struct{})
	go func() {
		defer close(flooded)
		ticker := time.NewTicker(testIdleSendGap)
		defer ticker.Stop()
		for {
			select {
			case <-stop:
				return
			case <-ticker.C:
				// The socket may already be gone at the end of the test.
				_, _ = pair.source.udp.Write(plain)
			}
		}
	}()
	defer func() {
		close(stop)
		<-flooded
	}()
	if delivered := waitClosed(t, pair.session, testIdleCloseWait); delivered != 0 {
		t.Errorf("session delivered %d unauthenticated packets, want none", delivered)
	}
	if !pair.session.EndedIdle() {
		t.Error("EndedIdle() = false, want an idle close despite unauthenticated RTP")
	}
	if pair.session.DroppedPackets() == 0 {
		t.Error("DroppedPackets() = 0, want the unauthenticated RTP counted as dropped")
	}
}

func TestZeroIdleTimeoutKeepsSilentSession(t *testing.T) {
	pair, _, _ := startIdlePair(t, 0, testMaxSources)
	wantOpen(t, pair.session, 3*testIdleTimeout)
	if pair.session.EndedIdle() {
		t.Error("EndedIdle() = true with the idle timeout off")
	}
}

func TestCleanSourceCloseIsNotAnIdleClose(t *testing.T) {
	pair, _, _ := startIdlePair(t, testIdleCloseWait, testMaxSources)
	if err := pair.source.Close(); err != nil {
		t.Fatalf("Source.Close() error = %v", err)
	}
	waitClosed(t, pair.session, testIdleCloseWait/2)
	if pair.session.EndedIdle() {
		t.Error("EndedIdle() = true after the source closed cleanly")
	}
}

func TestListenRejectsNegativeIdleTimeout(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	allowed := certificateFingerprint(newTestCertificate(t, "dj-computer"))
	gateway, err := Listen(loopback, GatewayConfig{
		Certificate:      gatewayCert,
		AllowedSources:   []Fingerprint{allowed},
		HandshakeTimeout: testHandshakeTimeout,
		MaxSources:       testMaxSources,
		QueuePackets:     testQueuePackets,
		IdleTimeout:      -time.Second,
	})
	if !errors.Is(err, ErrInvalidConfig) {
		t.Errorf("Listen() error = %v, want %v", err, ErrInvalidConfig)
	}
	if gateway != nil {
		t.Errorf("Listen() gateway = %v, want nil", gateway)
		_ = gateway.Close()
	}
}

// strayAlert is a DTLS 1.2 alert record in epoch one: content type 21,
// version, epoch, sequence number, length, then an encrypted alert. A
// peer answers a close with such a record. A gateway that holds no keys
// for the address cannot read it.
var strayAlert = []byte{
	21, 0xfe, 0xfd, 0, 1, 0, 0, 0, 0, 0, 1, 0, 16,
	0x5a, 0x11, 0xc3, 0x9e, 0x27, 0x80, 0x4d, 0xf6, 0x3b, 0xa2, 0x19, 0x7c, 0xe4, 0x05, 0xd8, 0x61,
}

func TestStrayDTLSRecordTakesNoSourceSlot(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	// One slot, and a handshake timeout far beyond the dial timeout. A
	// stray record that took the slot would lock the source out.
	gateway, err := Listen(loopback, GatewayConfig{
		Certificate:      gatewayCert,
		AllowedSources:   []Fingerprint{certificateFingerprint(sourceCert)},
		HandshakeTimeout: 10 * testHandshakeTimeout,
		MaxSources:       1,
		QueuePackets:     testQueuePackets,
	})
	if err != nil {
		t.Fatalf("Listen() error = %v", err)
	}
	t.Cleanup(func() {
		if err := gateway.Close(); err != nil {
			t.Errorf("Gateway.Close() error = %v", err)
		}
	})
	stranger, err := net.DialUDP("udp", nil, gateway.Addr())
	if err != nil {
		t.Fatalf("DialUDP() error = %v", err)
	}
	defer stranger.Close()
	if _, err := stranger.Write(strayAlert); err != nil {
		t.Fatalf("Write() error = %v", err)
	}
	// The gateway reads datagrams in order, so the stray record is
	// handled before the handshake below.
	if _, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert)); err != nil {
		t.Fatalf("DialSource() after a stray DTLS record error = %v, want the free slot", err)
	}
	acceptSession(t, gateway)
}

func TestStartsHandshake(t *testing.T) {
	clientHello := []byte{22, 0xfe, 0xfd, 0, 0, 0, 0, 0, 0, 0, 0, 0, 12, 1, 0, 0, 0}
	laterEpoch := append([]byte(nil), clientHello...)
	laterEpoch[4] = 1
	serverHello := append([]byte(nil), clientHello...)
	serverHello[13] = 2
	tests := []struct {
		name     string
		datagram []byte
		want     bool
	}{
		{"client hello in epoch zero", clientHello, true},
		{"alert", strayAlert, false},
		{"handshake record in a later epoch", laterEpoch, false},
		{"another handshake message", serverHello, false},
		{"record header only", clientHello[:13], false},
		{"truncated header", clientHello[:5], false},
		{"empty", nil, false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := startsHandshake(tt.datagram); got != tt.want {
				t.Errorf("startsHandshake() = %v, want %v", got, tt.want)
			}
		})
	}
}
