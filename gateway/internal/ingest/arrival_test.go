package ingest

import (
	"context"
	"net"
	"sync/atomic"
	"testing"
	"time"
)

// The stamp must name the arrival, not the later read from the queue.
func TestReadPacketStampsArrival(t *testing.T) {
	gatewayCert := newTestCertificate(t, "gateway")
	sourceCert := newTestCertificate(t, "dj-computer")
	var now atomic.Int64
	gateway, err := Listen(&net.UDPAddr{IP: net.IPv4(127, 0, 0, 1)}, GatewayConfig{
		Certificate: gatewayCert, AllowedSources: []Fingerprint{certificateFingerprint(sourceCert)},
		HandshakeTimeout: testReadTimeout, MaxSources: 1, QueuePackets: 16,
		Monotonic: func() time.Duration { return time.Duration(now.Load()) },
	})
	if err != nil {
		t.Fatalf("Listen() error = %v", err)
	}
	t.Cleanup(func() { _ = gateway.Close() })
	source, err := dialTestSource(t, gateway, sourceCert, certificateFingerprint(gatewayCert))
	if err != nil {
		t.Fatalf("DialSource() error = %v", err)
	}
	session := acceptSession(t, gateway)
	ctx, cancel := context.WithTimeout(context.Background(), testReadTimeout)
	defer cancel()
	for i, packet := range syntheticPackets(3) {
		arrival := time.Duration(i+1) * time.Second
		now.Store(int64(arrival))
		if err := source.WriteRTP(packet); err != nil {
			t.Fatalf("WriteRTP() error = %v", err)
		}
		for deadline := time.Now().Add(testReadTimeout); len(session.packets) == 0; time.Sleep(time.Millisecond) {
			if time.Now().After(deadline) {
				t.Fatal("the packet never reached the queue")
			}
		}
		now.Store(int64(arrival + time.Hour))
		got, err := session.ReadPacket(ctx)
		if err != nil {
			t.Fatalf("ReadPacket() error = %v", err)
		}
		if got.Arrival != arrival || got.RTP.SequenceNumber != packet.SequenceNumber {
			t.Fatalf("packet %d arrived at %v, want %v", got.RTP.SequenceNumber, got.Arrival, arrival)
		}
	}
}
