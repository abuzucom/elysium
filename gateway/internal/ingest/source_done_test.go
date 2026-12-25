package ingest

import (
	"testing"
	"time"
)

// wantSourceDone waits until the source reports the end of its session.
func wantSourceDone(t *testing.T, source *Source) {
	t.Helper()
	select {
	case <-source.Done():
	case <-time.After(testReadTimeout):
		t.Fatalf("Source.Done() still open %v after the session ended", testReadTimeout)
	}
}

// wantSourceOpen fails when the source reports an end within wait.
func wantSourceOpen(t *testing.T, source *Source, wait time.Duration) {
	t.Helper()
	select {
	case <-source.Done():
		t.Fatal("Source.Done() closed while the session was healthy")
	case <-time.After(wait):
	}
}

func TestSourceLearnsThatGatewayClosedSession(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(sourceCert))
	source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	session := acceptSession(t, gateway)
	for _, packet := range syntheticPackets(3) {
		if err := source.WriteRTP(packet); err != nil {
			t.Fatalf("WriteRTP() error = %v", err)
		}
	}
	readPackets(t, session, 3)
	wantSourceOpen(t, source, testRejectWait)

	// A newer source took the program over, for example.
	if err := session.Close(); err != nil {
		t.Fatalf("Session.Close() error = %v", err)
	}
	wantSourceDone(t, source)
}

func TestSourceLearnsAboutIdleClose(t *testing.T) {
	pair, _, _ := startIdlePair(t, testIdleTimeout, testMaxSources)
	wantSourceDone(t, pair.source)
	if !pair.session.EndedIdle() {
		t.Error("EndedIdle() = false, want the idle close that ended the source session")
	}
}

func TestSourceDoneClosesAfterOwnClose(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(sourceCert))
	source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	acceptSession(t, gateway)
	wantSourceOpen(t, source, testRejectWait)
	if err := source.Close(); err != nil {
		t.Fatalf("Source.Close() error = %v", err)
	}
	wantSourceDone(t, source)
}

// A close from the gateway side must reach the source every time. The
// DTLS library marks a conn closed before it writes the close alert. A
// gateway that shut the datagram path at that moment lost the alert in
// about one close out of ten.
func TestGatewayCloseAlwaysReachesSource(t *testing.T) {
	const rounds = 40
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startCloseGateway(t, gatewayCert, certificateFingerprint(sourceCert))
	for round := range rounds {
		source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
		if err != nil {
			t.Fatalf("round %d: DialSource() error = %v", round, err)
		}
		session := acceptSession(t, gateway)
		if err := session.Close(); err != nil {
			t.Fatalf("round %d: Session.Close() error = %v", round, err)
		}
		select {
		case <-source.Done():
		case <-time.After(testReadTimeout):
			t.Fatalf("round %d: the source never learned about the gateway close", round)
		}
		if err := source.Close(); err != nil {
			t.Fatalf("round %d: Source.Close() error = %v", round, err)
		}
		// The one slot must be free before the next round dials.
		waitClosed(t, session, testReadTimeout)
	}
}

func TestIdleCloseAlwaysReachesSource(t *testing.T) {
	const rounds = 15
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	gateway := startIdleGateway(t, gatewayCert, testIdleTimeout/4, 1, certificateFingerprint(sourceCert))
	for round := range rounds {
		source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
		if err != nil {
			t.Fatalf("round %d: DialSource() error = %v", round, err)
		}
		session := acceptSession(t, gateway)
		select {
		case <-source.Done():
		case <-time.After(testReadTimeout):
			t.Fatalf("round %d: the source never learned about the idle close", round)
		}
		if !session.EndedIdle() {
			t.Fatalf("round %d: EndedIdle() = false after an idle close", round)
		}
		if err := source.Close(); err != nil {
			t.Fatalf("round %d: Source.Close() error = %v", round, err)
		}
		waitClosed(t, session, testReadTimeout)
	}
}
