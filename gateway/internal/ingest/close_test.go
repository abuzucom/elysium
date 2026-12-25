package ingest

import (
	"context"
	"crypto/tls"
	"errors"
	"testing"
	"time"
)

// startCloseGateway starts a gateway with one source slot and a handshake
// timeout far beyond the dial timeout. A slot that stayed taken would
// lock the next source out for the whole test.
func startCloseGateway(t *testing.T, gatewayCert tls.Certificate, allowed ...Fingerprint) *Gateway {
	t.Helper()
	gateway, err := Listen(loopback, GatewayConfig{
		Certificate:      gatewayCert,
		AllowedSources:   allowed,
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
	return gateway
}

func TestSessionCloseEndsSessionAndFreesSlot(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	firstCert := newTestCertificate(t, "dj-computer")
	secondCert := newTestCertificate(t, "backup-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(firstCert), certificateFingerprint(secondCert))
	if _, err := dialTestSource(t, gateway, firstCert, certificateFingerprint(gatewayCert)); err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	first := acceptSession(t, gateway)

	if err := first.Close(); err != nil {
		t.Fatalf("Session.Close() error = %v", err)
	}
	if delivered := waitClosed(t, first, testReadTimeout); delivered != 0 {
		t.Errorf("closed session delivered %d packets, want none", delivered)
	}
	if first.EndedIdle() {
		t.Error("EndedIdle() = true after Session.Close(), want false")
	}

	// The only slot is free again for another pinned source.
	second, err := dialTestSource(t, gateway, secondCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() after Session.Close() error = %v, want the freed slot", err)
	}
	session := acceptSession(t, gateway)
	if got := session.SourceFingerprint(); got != certificateFingerprint(secondCert) {
		t.Errorf("SourceFingerprint() = %x, want the second source", got)
	}
	packets := syntheticPackets(3)
	for _, packet := range packets {
		if err := second.WriteRTP(packet); err != nil {
			t.Fatalf("WriteRTP() error = %v", err)
		}
	}
	if got := readPackets(t, session, len(packets)); payloadDigest(got) != payloadDigest(packets) {
		t.Error("the second source delivered payloads that differ from the sent payloads")
	}
}

func TestSessionCloseKeepsQueuedPacketsReadable(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(sourceCert))
	source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	session := acceptSession(t, gateway)
	packets := syntheticPackets(5)
	for _, packet := range packets {
		if err := source.WriteRTP(packet); err != nil {
			t.Fatalf("WriteRTP() error = %v", err)
		}
	}
	// Wait until the gateway read loop has queued every packet.
	deadline := time.Now().Add(testReadTimeout)
	for len(session.packets) < len(packets) {
		if time.Now().After(deadline) {
			t.Fatalf("gateway queued %d of %d packets", len(session.packets), len(packets))
		}
		time.Sleep(time.Millisecond)
	}
	if err := session.Close(); err != nil {
		t.Fatalf("Session.Close() error = %v", err)
	}
	if delivered := waitClosed(t, session, testReadTimeout); delivered != len(packets) {
		t.Errorf("closed session delivered %d queued packets, want %d", delivered, len(packets))
	}
}

func TestSessionCloseIsIdempotent(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(sourceCert))
	if _, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert)); err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	session := acceptSession(t, gateway)
	for i := range 3 {
		if err := session.Close(); err != nil {
			t.Fatalf("Session.Close() call %d error = %v", i+1, err)
		}
	}
	waitClosed(t, session, testReadTimeout)
	// A close after the session already ended must not fail either.
	if err := session.Close(); err != nil {
		t.Fatalf("Session.Close() after the end error = %v", err)
	}
}

func TestRTPAfterSessionCloseIsIgnored(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(sourceCert))
	source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	session := acceptSession(t, gateway)
	if err := session.Close(); err != nil {
		t.Fatalf("Session.Close() error = %v", err)
	}
	waitClosed(t, session, testReadTimeout)
	// The source may not have noticed the close yet. Its RTP must reach
	// no session and must open none.
	for _, packet := range syntheticPackets(5) {
		// The source socket may refuse once the close arrives.
		_ = source.WriteRTP(packet)
	}
	ctx, cancel := context.WithTimeout(context.Background(), testRejectWait)
	defer cancel()
	if _, err := session.ReadRTP(ctx); !errors.Is(err, ErrClosed) {
		t.Errorf("ReadRTP() on the closed session error = %v, want %v", err, ErrClosed)
	}
	assertNoSession(t, gateway)
}
